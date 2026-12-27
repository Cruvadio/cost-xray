from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from cost_xray import addon, cli, detectors, materialize, pricing_map
from cost_xray.adapters import anthropic, openai


@pytest.mark.parametrize('path', [
    r'I:\Documents\Проект 1\Xray',
    r'\\server\Share\Project, One',
    'C:/Work/My Project',
    'C:\\',
    '/home/project',
])
def test_project_paths(path):
    text = ('invoked in the following environment:\r\n'
            f'Primary working directory: {path}\r\nPlatform: win32')
    claude = {'request': {'system': [{'text': text}]}}
    codex = {'frame': {'input': [{'text': f'<cwd>{path}</cwd>'}]}}
    assert anthropic.project_name([claude]) == path
    assert openai.project_name([codex]) == path


def test_skill_path():
    assert detectors.skill_load(
        'Base directory for this skill: C:\\My Skills\\unit-test\\\r\nBody'
    ) == 'unit-test'


@pytest.mark.parametrize('sid', [
    r'..\outside', '/root', 'nul.txt', 'CON', 'test:', 'x.', 'a' * 300,
])
def test_session_directory_is_portable(sid):
    component = addon._session_component(sid)
    assert component.startswith('id-')
    assert addon._session_component(sid) == component
    assert addon._session_component('sess-123') == 'sess-123'


def test_cli_refuses_custom_endpoint(monkeypatch, capsys):
    monkeypatch.setenv('COST_XRAY_LOCAL_COUNTS', '0')
    monkeypatch.setenv('ANTHROPIC_BASE_URL', 'https://example.invalid/private')
    assert cli.main(['claude']) == 2
    assert 'private' not in capsys.readouterr().err


def test_no_provider_calibration_in_local_mode(monkeypatch):
    monkeypatch.setenv('COST_XRAY_LOCAL_COUNTS', '1')
    monkeypatch.setattr(materialize.count_tokens, 'auth_headers',
                        lambda: pytest.fail('must not read credentials'))
    assert materialize._exact_pins({}, [], 'test', 'claude', None) == (None, None)


def test_pipe_error_does_not_mask_unrelated_failure():
    consumer = addon._Materializer()

    class BadStream:
        def write(self, data):
            raise PermissionError()

    class Process:
        stdin = BadStream()

        def poll(self):
            return None

    consumer._proc = Process()
    with pytest.raises(PermissionError):
        consumer.send()


# The server waits for proof that the child saw the first SSE event
# before sending the rest. A buffering proxy cannot pass this handshake.
_CLIENT = r"""
import http.client, json, os, pathlib, sys
from urllib.parse import urlsplit
url = urlsplit(os.environ['ANTHROPIC_BASE_URL'])
assert url.hostname == '127.0.0.1'
assert sys.argv[1:] == ['--print', 'one & two']
pathlib.Path('port').write_text(str(url.port))
conn = http.client.HTTPConnection(url.hostname, url.port, timeout=12)
body = dict(model='claude-opus-4-8', stream=True,
            system=r'invoked in the following environment: Primary working directory: I:\Test Dir\Demo',
            messages=[dict(role='user', content='test')])
conn.request('POST', '/v1/messages', json.dumps(body), {
    'content-type': 'application/json', 'user-agent': 'claude-cli',
    'x-session-id': 'session-1', 'x-api-key': 'fixture-must-be-redacted'})
resp = conn.getresponse()
assert resp.status == 200 and b'message_start' in resp.readline()
pathlib.Path('received').touch()
assert b'message_delta' in resp.read()
conn.close()
sys.exit(17)
"""


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows launcher integration')
def test_claude_process_stream_and_report(tmp_path):
    home = tmp_path / 'Test Home'
    state = home / '.cost-xray'
    state.mkdir(parents=True)
    shutil.copyfile(pricing_map._BUNDLED, state / 'litellm_prices.json')
    client = home / 'agent fixture.py'
    client.write_text(_CLIENT, encoding='utf-8')
    streamed = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers['content-length']))
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            self.wfile.write(
                b'data: {"type":"message_start","message":{"usage":{"input_tokens":2000}}}\n\n'
            )
            for _ in range(250):
                if (home / 'received').is_file():
                    streamed.set()
                    break
                streamed.wait(0.02)
            self.wfile.write(
                b'data: {"type":"content_block_start","index":0,'
                b'"content_block":{"type":"text","text":"ok"}}\n\n'
                b'data: {"type":"content_block_stop","index":0}\n\n'
                b'data: {"type":"message_delta","usage":{"output_tokens":10}}\n\n'
            )

    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home),
               PYTHONPATH=str(Path(cli.__file__).resolve().parents[1]),
               COST_XRAY_LOCAL_COUNTS='1')
    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = subprocess.run(
                [sys.executable, '-c',
                 'import sys, asyncio; from cost_xray.cli import _capture; '
                 'sys.exit(asyncio.run(_capture([sys.executable, *sys.argv[2:]], sys.argv[1])))',
                 f'http://127.0.0.1:{server.server_port}', str(client),
                 '--print', 'one & two'],
                cwd=home, env=env, capture_output=True, timeout=40,
            )
        finally:
            server.shutdown()
            thread.join()
    assert result.returncode == 17, result.stderr
    assert streamed.is_set()
    with socket.socket() as sock:
        sock.settimeout(2)
        assert sock.connect_ex(('127.0.0.1', int((home / 'port').read_text()))) != 0
    session = state / 'sessions' / 'claude' / 'session-1'
    summary = json.loads((session / 'summary.json').read_text(encoding='utf-8'))
    assert summary['n_turns'] == 1
    assert summary['bill'] > 0
    assert summary['project'] == r'I:\Test Dir\Demo'
    assert summary['columns']['fresh'] == 2000
    assert summary['columns']['output'] == 10
    assert (session.parent / '_rollup.json').exists()
    for path in session.glob('*.json*'):
        assert b'fixture-must-be-redacted' not in path.read_bytes()
