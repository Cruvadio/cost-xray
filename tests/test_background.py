from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from cost_xray import addon, background, cli, materialize_daemon, pricing_map


@pytest.fixture
def home(tmp_path, monkeypatch):
    folder = tmp_path / 'Тест с пробелами'
    folder.mkdir()
    monkeypatch.setenv('HOME', str(folder))
    monkeypatch.setenv('USERPROFILE', str(folder))
    return folder / '.cost-xray'


def test_status_is_passive_and_ignores_stale_pid(home, monkeypatch, capsys):
    monkeypatch.setattr(background.autostart, 'status', lambda: 'other')
    assert cli.main(['service', 'status', '--json']) == 0
    data = json.loads(capsys.readouterr().out)
    assert not data['running'] and not data['owned'] and data['autostart'] == 'other'
    assert not home.exists()
    home.mkdir()
    (home / 'service.json').write_text(json.dumps({'pid': os.getpid()}))
    (home / 'service.lock').touch()
    assert not background.status()['running']
    assert not background.notify(home)
    assert not (home / 'wake').exists()


def test_wrong_owner_and_unresponsive_worker_never_consume_notifications(home):
    home.mkdir()
    state = dict(install='other', heartbeat=time.time(), instance='a', worker_pid=1)
    with background._lock(home / 'service.lock'):
        background._publish(home / 'service.json', state)
        assert not background.notify(home)
        if sys.platform == 'win32':
            with pytest.raises(RuntimeError, match='Another installation'):
                background.control('stop')
        state.update(install=background._INSTALL, heartbeat=1)
        background._publish(home / 'service.json', state)
        assert not background.notify(home)
    assert not (home / 'stop.json').exists()


def test_capture_guard_and_cli_preview_exclude_cleanup(home, capsys):
    with background.capture_guard(), background.capture_guard():
        assert cli.main(['prune', '--older-than', '30']) == 0
        assert 'Preview only' in capsys.readouterr().out
        assert cli.main(['prune', '--older-than', '30', '--apply']) == 1
        assert 'capture or cleanup is active' in capsys.readouterr().err
    with background.capture_guard(cleanup=True), pytest.raises(RuntimeError):
        with background.capture_guard():
            pytest.fail('A cleanup must exclude a new capture')
    with pytest.raises(SystemExit):
        cli.main(['prune', '--older-than', '30', '--app'])
    with pytest.raises(SystemExit):
        cli.main(['prune', '--older-than', '0', '--apply'])


def test_pruned_capture_is_preserved_if_session_resumes(home, monkeypatch):
    sessions = home / 'sessions'
    monkeypatch.setattr(addon, 'SESSIONS', sessions)
    flow = SimpleNamespace(request=SimpleNamespace(
        headers={'user-agent': 'codex', 'thread-id': 'session'}, path='/v1/responses'))
    for i in range(3):
        path = addon._session_dir(flow, {})
        assert path.name == ('session' if not i else f'session.resume-{i}')
        assert addon._session_dir(flow, {}) == path
        (path / 'meta.json').write_text('{"n_turns": 2}')
        (path / '.pruned').touch()
    assert materialize_daemon.capture_broken_sessions(sessions) == []


def test_supervisor_recovers_when_child_exits(home, monkeypatch):
    home.mkdir()
    launched = []
    state = dict(instance='this-job', restarts=0)
    # First child exits unexpectedly. The second acknowledges the wake and signals stop.
    class Pipe:
        def __init__(self, number):
            self.number = number

        def write(self, data):
            assert data == b'\n'
            if self.number == 2:
                background._publish(home / 'stop.json', dict(instance='this-job'))

        def flush(self):
            if self.number == 1:
                raise BrokenPipeError

        def close(self):
            if self.number == 1:
                raise BrokenPipeError

    def launch(*args, **kwargs):
        number = len(launched) + 1
        assert number <= 2
        launched.append(args)
        return SimpleNamespace(pid=number, stdin=Pipe(number),
                               poll=lambda: 1 if number == 1 else None, wait=lambda: 0)

    monkeypatch.setattr(background, '_launch', launch)
    times = iter(range(10))
    monkeypatch.setattr(background, 'time', SimpleNamespace(
        monotonic=lambda: next(times), sleep=lambda _: None, time=time.time))
    background._supervise(home, state)
    assert state['restarts'] == 1 and state['worker_pid'] == 2
    assert launched == [('cost_xray.materialize_daemon', '--watch')] * 2


def _write_capture(directory):
    directory.mkdir(parents=True)
    ts = time.time() - 10 * 86400
    meta = dict(agent='claude', session_id=directory.name, n_turns=1, last_seen=ts)
    (directory / 'meta.json').write_text(json.dumps(meta), encoding='utf-8')
    record = dict(ts=ts, request=dict(model='claude-opus-4-8', messages=[dict(role='user', content='hi')]),
                  response=dict(streaming=False, body=dict(content=[dict(type='text', text='ok')])),
                  usage=dict(input_tokens=20, output_tokens=10), status=200)
    (directory / 'raw.jsonl').write_text(json.dumps(record) + '\n', encoding='utf-8')
    for path in directory.iterdir():
        os.utime(path, (ts, ts))


def _wait_report(directory):
    deadline = time.monotonic() + 25
    while not (directory / 'summary.json').exists():
        assert time.monotonic() < deadline, 'Background materialization timed out'
        time.sleep(0.1)
    report = json.loads((directory / 'summary.json').read_text(encoding='utf-8'))
    assert report['n_turns'] == 1
    assert report['columns']['fresh'] == 20
    assert report['columns']['output'] == 10


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows report worker')
def test_real_worker_concurrent_start_wake_and_restart(home, monkeypatch):
    home.mkdir()
    shutil.copyfile(pricing_map._BUNDLED, home / 'litellm_prices.json')
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(home / 'empty'))
    for key in ('ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_API_KEY', 'COST_XRAY_ANTHROPIC_API_KEY'):
        monkeypatch.delenv(key, raising=False)

    def invoke(action):
        return subprocess.run([sys.executable, '-I', '-m', 'cost_xray.cli', action],
                              env=os.environ.copy(), check=True, capture_output=True,
                              timeout=45).stdout

    first = home / 'sessions' / 'claude' / 'missed'
    second = first.with_name('wake')
    _write_capture(first)
    try:
        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(invoke, ['start', 'start']))
        state = background.status()
        assert state['running'] and state['owned']
        assert all(f"PID {state['pid']},".encode() in response for response in responses)
        _wait_report(first)
        _write_capture(second)
        monkeypatch.setattr(addon, 'OUT', home)
        monkeypatch.setattr(addon, '_ensure_consumer', lambda: pytest.fail('Unexpected fallback'))
        addon._signal_materialize()
        _wait_report(second)
        assert b'running' in invoke('restart')
        assert state['pid'] != background.status()['pid']
    finally:
        invoke('stop')
    assert not background.status()['running']
    assert b'stopped' in invoke('stop')
    assert not (home / 'service.json').exists()
    _wait_report(first)
    assert cli.main(['prune', '--older-than', '3', '--apply']) == 0
    for directory in (first, second):
        assert not (directory / 'raw.jsonl').exists()
        assert (directory / '.pruned').exists()
        _wait_report(directory)


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows report worker')
def test_two_live_captures_share_a_worker_and_block_pruning(home):
    home.mkdir()
    shutil.copyfile(pricing_map._BUNDLED, home / 'litellm_prices.json')
    barrier = threading.Barrier(3, timeout=20)
    release = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers['content-length']))
            barrier.wait()
            release.wait(20)
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"content":[{"type":"text","text":"ok"}],'
                             b'"usage":{"input_tokens":20,"output_tokens":10}}')

    client = """
import http.client,json,os,sys,urllib.parse
endpoint = urllib.parse.urlsplit(os.environ['ANTHROPIC_BASE_URL'])
conn = http.client.HTTPConnection(endpoint.hostname, endpoint.port, timeout=25)
body = dict(model='claude-opus-4-8', messages=[dict(role='user', content='hi')])
conn.request('POST','/v1/messages',json.dumps(body),
             {'user-agent':'claude-cli','x-session-id': sys.argv[1]})
resp = conn.getresponse()
assert resp.status == 200 and resp.read()
conn.close()
print(endpoint.port)
"""
    driver = """
import sys,asyncio
from cost_xray.cli import _capture
sys.exit(asyncio.run(_capture([sys.executable, '-I', '-c', sys.argv[2], sys.argv[3]], sys.argv[1])))
"""

    def run_capture(sid):
        return subprocess.check_output(
            [sys.executable, '-I', '-c', driver, url, client, sid],
            env=dict(os.environ, COST_XRAY_LOCAL_COUNTS='1'), cwd=home, timeout=40,
        ).strip()

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        url = f'http://127.0.0.1:{server.server_port}'
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            worker = background.control('start')
            with ThreadPoolExecutor(2) as pool:
                captures = [pool.submit(run_capture, sid) for sid in ('one', 'two')]
                try:
                    barrier.wait()
                    assert cli.main(['prune', '--older-than', '1', '--apply']) == 1
                finally:
                    release.set()
                assert len({int(task.result()) for task in captures}) == 2
            for sid in ('one', 'two'):
                _wait_report(home / 'sessions' / 'claude' / sid)
            assert background.status()['worker_pid'] == worker['worker_pid']
        finally:
            server.shutdown()
            thread.join(timeout=5)
            background.control('stop')
