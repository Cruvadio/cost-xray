"""Explicit, per-invocation capture for native Windows terminals."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import signal
import sys
import tempfile
from pathlib import Path

from cost_xray import __version__, runtime

_UPSTREAM = 'https://api.anthropic.com'
_HELP = """usage: cx [command] [options]

  cx               open the live cost dashboard
  cx gui [--tray]  open the Windows dashboard or start in the system tray
  cx claude        run native Claude Code with local capture for this run
  cx codex         run native Codex CLI (ChatGPT login) with local capture
  cx codex --api   use the OpenAI API endpoint for API-key authentication
  cx desktop       view local Codex Desktop usage (no proxy, see --help)
  cx status        show stored sessions and estimated API costs
  cx refresh       rebuild stale reports from saved captures
  cx start         start one background report worker for this user
  cx stop          stop the worker and keep existing reports
  cx restart       restart the worker and scan for missed updates
  cx service status [--json]      inspect the report worker
  cx autostart on|off|status      manage Windows logon startup
  cx gui-startup on|off|status    manage dashboard startup in the tray
  cx prune --older-than DAYS [--apply]  preview or remove old raw captures

Capture stores request and response content under ~/.cost-xray/sessions.
Only start capture for work you want to record.
"""


class _AgentRun:
    """Start the child only after mitmproxy owns its loopback socket."""

    def __init__(self, master, command, codex_path):
        self.master = master
        self.command = command
        self.codex_path = codex_path
        self.task = None

    def running(self):
        self.task = asyncio.create_task(self._run())
        self.task.add_done_callback(lambda _: self.master.shutdown())

    def requestheaders(self, flow):
        if self.codex_path:
            flow.metadata['cost_xray.codex'] = True

    def responseheaders(self, flow):
        if 'text/event-stream' in flow.response.headers.get('content-type', ''):
            # Relay each SSE chunk immediately and keep the body for addon.py.
            flow.response.stream = True

    async def _run(self):
        server = self.master.addons.get('proxyserver')
        # HTTPS reverse mode can report the same binding for TCP and UDP.
        addresses = server.listen_addrs()
        if not addresses or any(a[0] != '127.0.0.1' for a in addresses):
            raise RuntimeError('Expected a loopback-only proxy')
        host, port = addresses[0][:2]
        if not port:
            raise RuntimeError('No local capture socket')
        local = f'http://{host}:{port}'
        command = self.command
        env = os.environ.copy()
        if self.codex_path:
            override = f'openai_base_url="{local}{self.codex_path}"'
            command = [command[0], '-c', override, *command[1:]]
            # Keep the plaintext loopback hop out of any inherited HTTP proxy.
            for name in ('NO_PROXY', 'no_proxy'):
                current = env.get(name, env.get('NO_PROXY', ''))
                if '127.0.0.1' not in current.split(','):
                    env[name] = ','.join(filter(None, (current, '127.0.0.1')))
        else:
            env['ANTHROPIC_BASE_URL'] = local
        print('cx: recording this run in ~/.cost-xray/sessions', file=sys.stderr)
        with runtime.external_agent(env):
            child = await asyncio.create_subprocess_exec(*command, env=env)
        # Both processes share the console. Let the agent handle Ctrl+C first.
        previous = signal.signal(signal.SIGINT, lambda *_: None)
        try:
            return await child.wait()
        finally:
            signal.signal(signal.SIGINT, previous)


async def _capture(command, upstream=_UPSTREAM, *, codex_path=None):
    from mitmproxy.options import Options
    from mitmproxy.tools.dump import DumpMaster

    from cost_xray import addon
    from cost_xray.background import capture_guard

    with capture_guard(), tempfile.TemporaryDirectory(prefix='cx-proxy-') as confdir:
        options = Options(
            mode=[f'reverse:{upstream}'], listen_host='127.0.0.1',
            listen_port=0, confdir=confdir,
        )
        master = DumpMaster(options, with_termlog=False, with_dumper=False)
        options.update(store_streamed_bodies=True, onboarding=False)
        runner = _AgentRun(master, command, codex_path)
        master.addons.add(addon, runner)
        try:
            await master.run()
            if runner.task is None:
                raise RuntimeError('Proxy stopped before the agent started')
            return await runner.task
        finally:
            addon.finish_capture()


def _status():
    from cost_xray import background

    root = Path.home() / '.cost-xray' / 'sessions'
    print(background.describe(background.status()))
    print(f'Capture is per invocation. Reports: {root}')
    count = 0
    for report in sorted(root.glob('*/*/summary.json')):
        try:
            data = json.loads(report.read_text(encoding='utf-8'))
            turns = int(data['n_turns'])
            bill = float(data['bill'])
        except (OSError, ValueError, TypeError, KeyError):
            print(f'Unreadable report: {report}', file=sys.stderr)
            continue
        count += 1
        project = str(data.get('project') or '-')
        project = ''.join(c if c.isprintable() else '?' for c in project)
        print(f'{report.parent.parent.name}  {report.parent.name}  '
              f'turns={turns}  USD {bill:.6f}  {project}')
    print(f'Saved reports: {count} (estimated API prices)')


def _manage(args):
    from cost_xray import autostart, background

    parser = argparse.ArgumentParser(prog='cx')
    commands = parser.add_subparsers(dest='command', required=True)
    for action in ('start', 'stop', 'restart'):
        commands.add_parser(action)
    service = commands.add_parser('service')
    service.add_argument('action', choices=['status'])
    service.add_argument('--json', action='store_true')
    for action in ('autostart', 'gui-startup'):
        commands.add_parser(action).add_argument('action', choices=['on', 'off', 'status'])
    prune = commands.add_parser('prune', allow_abbrev=False,
                                description='Keep reports and remove expired CLI captures.')
    prune.add_argument('--older-than', type=int, required=True, metavar='DAYS')
    prune.add_argument('--apply', action='store_true', help='Delete eligible raw data permanently')
    options = parser.parse_args(args)
    if options.command == 'service':
        state = background.status()
        state['gui_autostart'] = autostart.gui_status()
        print(json.dumps(state) if options.json else background.describe(state))
    elif options.command == 'gui-startup':
        if options.action != 'status':
            autostart.set_gui_enabled(options.action == 'on')
        print(f'Dashboard startup: {autostart.gui_status()}')
    elif options.command == 'autostart':
        if options.action != 'status':
            autostart.set_enabled(options.action == 'on')
        print(f'Logon startup: {autostart.status()}')
    elif options.command == 'prune':
        from cost_xray import retention

        if options.older_than < 1:
            prune.error('Specify at least one day.')
        root = Path.home() / '.cost-xray' / 'sessions'
        if options.apply:
            with background.capture_guard(cleanup=True):
                stats = retention.prune(root, options.older_than, apply=True)
        else:
            stats = retention.prune(root, options.older_than)
        label = 'Removed' if options.apply else 'Preview only. Eligible'
        print(f"{label}: {stats['sessions']} sessions, {stats['bytes']} bytes. "
              f"Skipped: {stats['skipped']}. Reports retained.")
    else:
        print(background.describe(background.control(options.command)))
    return 0


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if args in (['-h'], ['--help']):
        print(_HELP)
        return 0
    if args == ['--version']:
        print(__version__)
        return 0
    if args and args[0] == 'gui':
        try:
            from cost_xray.gui import main as gui
        except ModuleNotFoundError as exc:
            if exc.name != 'PySide6':
                raise
            print('cx: run install.ps1 to install the Windows dashboard', file=sys.stderr)
            return 1
        return gui(args[1:])
    if args and args[0] in ('start', 'stop', 'restart', 'autostart', 'gui-startup', 'service', 'prune'):
        import portalocker
        try:
            return _manage(args)
        except (OSError, ValueError, OverflowError, RuntimeError, portalocker.exceptions.LockException) as exc:
            print(f'cx: {exc}', file=sys.stderr)
            return 1
    desktop_view = args[:1] == ['desktop']
    if not desktop_view:
        # Avoid automatic count_tokens calls when processing captured requests.
        os.environ['COST_XRAY_LOCAL_COUNTS'] = '1'
    if not args or desktop_view:
        try:
            if desktop_view:
                from cost_xray.desktop import main as desktop
                return desktop(args[1:])
            from cost_xray.tui_app import main as dashboard
        except ModuleNotFoundError as exc:
            if exc.name != 'textual':
                raise
            print('cx: install cost-xray[windows] to enable the dashboard', file=sys.stderr)
            return 1
        dashboard()
        return 0
    if args == ['status']:
        _status()
        return 0
    if args == ['refresh']:
        from cost_xray.materialize_daemon import sweep_once
        print(f'Processed {len(sweep_once())} sessions')
        return 0
    if args[0] == 'codex':
        from cost_xray.codex_cli import prepare
        try:
            command, upstream, path = prepare(args[1:])
            return asyncio.run(_capture(command, upstream, codex_path=path))
        except (OSError, RuntimeError, ValueError) as exc:
            print(f'cx: {exc}', file=sys.stderr)
            return 127 if isinstance(exc, FileNotFoundError) else 2
    if args[0] != 'claude':
        print(_HELP, file=sys.stderr)
        return 2
    if os.environ.get('ANTHROPIC_BASE_URL', _UPSTREAM).rstrip('/') != _UPSTREAM:
        print('cx: custom ANTHROPIC_BASE_URL is unsupported. '
              'Your endpoint was left unchanged.', file=sys.stderr)
        return 2
    exe = shutil.which('claude.exe' if os.name == 'nt' else 'claude')
    if not exe:
        print('cx: native Claude Code executable missing from PATH', file=sys.stderr)
        return 127
    try:
        return asyncio.run(_capture([exe, *args[1:]]))
    except (OSError, RuntimeError) as exc:
        print(f'cx: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
