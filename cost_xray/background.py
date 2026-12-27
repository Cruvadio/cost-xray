"""Per-user Windows report worker. No system proxy, listener or PID-based kills."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager, suppress
from pathlib import Path
from uuid import uuid4

import portalocker

from cost_xray import autostart, runtime

_POLL = 0.25
_SWEEP = 30
_FLAGS = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
_INSTALL = runtime.installation_id(sys.prefix)


def _root():
    return Path.home() / '.cost-xray'


def _lock(path, *, timeout=0, shared=False):
    mode = portalocker.LOCK_SH if shared else portalocker.LOCK_EX
    return portalocker.Lock(path, mode='a+b', flags=mode | portalocker.LOCK_NB,
                            timeout=timeout, check_interval=0.05)


@contextmanager
def capture_guard(*, cleanup=False):
    """Allow simultaneous captures, exclude cleanup while any agent is live."""
    root = _root()
    root.mkdir(exist_ok=True)
    guard = _lock(root / 'captures.lock', shared=not cleanup)
    try:
        guard.acquire()
    except portalocker.exceptions.AlreadyLocked as exc:
        raise RuntimeError('A capture or cleanup is active. Try again when it finishes.') from exc
    try:
        yield
    finally:
        guard.release()


def _running(root):
    path = root / 'service.lock'
    if not path.exists():
        return False
    try:
        with _lock(path):
            return False
    except portalocker.exceptions.AlreadyLocked:
        return True


def _read(path):
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _publish(path, data):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data), encoding='utf-8')
    # A short overlapping read can prevent ReplaceFile on Windows.
    for attempt in range(5):
        try:
            tmp.replace(path)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.03)


def _active(root):
    return _read(root / 'service.json') if _running(root) else {}


def status():
    state = _active(_root())
    return dict(running=bool(state), owned=state.get('install') == _INSTALL,
                pid=state.get('pid'), worker_pid=state.get('worker_pid'),
                restarts=state.get('restarts', 0), heartbeat=state.get('heartbeat'),
                autostart=autostart.status())


def describe(state):
    if state['running']:
        owner = '' if state['owned'] else ' (other installation)'
        label = f"running{owner}, PID {state['pid']}, worker restarts {state['restarts']}"
    else:
        label = 'stopped'
    return f"Report worker: {label}. Logon startup: {state['autostart']}."


def notify(root):
    """Fall back to the capture's own reader if there is no responsive worker."""
    try:
        state = _active(root)
        if (state.get('install') != _INSTALL or not state.get('worker_pid')
                or abs(time.time() - state.get('heartbeat', 0)) > 15):
            return False
        (root / 'wake').touch()
        return _active(root).get('instance') == state['instance'] and not (root / 'stop.json').exists()
    except (OSError, KeyError, TypeError, portalocker.exceptions.LockException):
        return False


def _launch(module, *args, stdin=subprocess.DEVNULL):
    if runtime.frozen():
        command, cwd, env = runtime.frozen_child(module, *args)
    else:
        exe = Path(sys.executable)
        if os.name == 'nt':
            exe = exe.with_name('python.exe')
        command = [str(exe), '-I', '-m', module, *args]
        cwd = sys.prefix
        env = dict(os.environ, COST_XRAY_LOCAL_COUNTS='1')
    return subprocess.Popen(
        command, env=env, cwd=cwd,
        stdin=stdin, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=_FLAGS,
    )


def _supervise(root, state):
    worker = None
    wake = root / 'wake'
    stop = root / 'stop.json'
    due = publish = 0
    retry = 0
    try:
        while _read(stop).get('instance') != state['instance']:
            now = time.monotonic()
            if worker and worker.poll() is not None:
                with suppress(OSError):
                    worker.stdin.close()
                worker = None
                retry = now + min(30, 2 ** min(state['restarts'], 5))
                state.update(worker_pid=None, restarts=state['restarts'] + 1)
                publish = 0
            if worker is None and now >= retry:
                worker = _launch('cost_xray.materialize_daemon', '--watch', stdin=subprocess.PIPE)
                state['worker_pid'] = worker.pid
                due = publish = 0
            if now >= publish:
                state['heartbeat'] = time.time()
                _publish(root / 'service.json', state)
                publish = now + 5
            if worker and (now >= due or wake.exists()):
                try:
                    wake.unlink(missing_ok=True)
                    worker.stdin.write(b'\n')
                    worker.stdin.flush()
                    due = now + _SWEEP
                except OSError:
                    # A disconnected Windows pipe may also raise EINVAL.
                    pass
            time.sleep(_POLL)
    finally:
        if worker:
            with suppress(OSError):
                if worker.poll() is None and wake.exists():
                    worker.stdin.write(b'\n')
            with suppress(OSError):
                worker.stdin.close()
            worker.wait()


def serve():
    root = _root()
    root.mkdir(exist_ok=True)
    (root / 'sessions').mkdir(exist_ok=True)
    try:
        with _lock(root / 'service.lock', timeout=0.5):
            state = dict(instance=uuid4().hex, install=_INSTALL, pid=os.getpid(), restarts=0)
            (root / 'stop.json').unlink(missing_ok=True)
            try:
                _supervise(root, state)
            finally:
                (root / 'service.json').unlink(missing_ok=True)
    except portalocker.exceptions.AlreadyLocked:
        return  # Already running, including a concurrent logon launch.


def _start(root):
    if _running(root):
        return
    # Ignore any state left by a previous interrupted supervisor.
    previous = _read(root / 'service.json').get('instance')
    child = _launch('cost_xray.background')
    # A standalone portable supervisor must first extract its own bundle.
    deadline = time.monotonic() + (30 if runtime.frozen() else 10)
    while time.monotonic() < deadline:
        state = _active(root)
        if state and state.get('instance') != previous:
            return
        if child.poll() is not None:
            break
        time.sleep(0.1)
    raise RuntimeError('Could not start the report worker. Check the installation.')


def _stop(root, state):
    _publish(root / 'stop.json', {'instance': state['instance']})
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if not _running(root):
            return
        time.sleep(0.1)
    raise RuntimeError('Worker is still finishing its current sweep. Check cx service status.')


def control(action):
    if os.name != 'nt':
        raise RuntimeError('Use the native service manager on macOS and Linux.')
    root = _root()
    root.mkdir(exist_ok=True)
    try:
        with _lock(root / 'control.lock', timeout=35):
            state = _active(root)
            if state and (state.get('install') != _INSTALL or not state.get('instance')):
                raise RuntimeError('Another installation owns the running report worker.')
            if action in ('stop', 'restart') and state:
                _stop(root, state)
            if action in ('start', 'restart'):
                _start(root)
            return status()
    except portalocker.exceptions.AlreadyLocked as exc:
        raise RuntimeError('Another service command is in progress.') from exc


if __name__ == '__main__':
    serve()
