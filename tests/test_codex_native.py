"""Opt-in Windows Codex CLI test against a loopback-only fake Responses service."""
from __future__ import annotations

import json
import os
import shutil
import ssl
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from cost_xray import cli, pricing_map

_EXE = os.environ.get('COST_XRAY_TEST_CODEX_EXE')
pytestmark = pytest.mark.skipif(
    sys.platform != 'win32' or not _EXE,
    reason='Set COST_XRAY_TEST_CODEX_EXE to a native Windows codex.exe',
)

# Only the disposable proxy process trusts this fixture CA. The CLI has an
# empty home, a synthetic API key and a closed proxy for non-local traffic.
_DRIVER = """
import sys
from unittest.mock import patch
from cost_xray import cli, codex_cli
with patch('certifi.where', return_value=sys.argv[1]), \
     patch.object(codex_cli, '_API', (sys.argv[2], sys.argv[3])):
    sys.exit(cli.main(['codex', '--api', '-c', 'cli_auth_credentials_store="file"',
                       'exec', '--ephemeral', '--ignore-user-config',
                       '--skip-git-repo-check', '--sandbox', 'read-only',
                       '-m', 'gpt-5-codex', 'reply fixture ok']))
"""


def _events():
    item = {'type': 'message', 'id': 'msg_1', 'role': 'assistant',
            'content': [{'type': 'output_text', 'text': 'fixture ok'}]}
    usage = {'input_tokens': 10000, 'input_tokens_details': {'cached_tokens': 1200},
             'output_tokens': 20, 'output_tokens_details': {'reasoning_tokens': 3},
             'total_tokens': 10020}
    yield {'type': 'response.created', 'response': {'id': 'resp_1'}}
    yield {'type': 'response.output_item.done', 'item': item}
    yield {'type': 'response.completed', 'response': {
        'id': 'resp_1', 'status': 'completed', 'model': 'gpt-5-codex',
        'output': [item], 'usage': usage,
    }}


def _websocket(ws):
    for _ in range(2):
        req = json.loads(ws.recv(timeout=10))
        for event in _events():
            ws.send(json.dumps(event))
        if req.get('generate') is not False:
            break


class _Fallback(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def do_GET(self):
        self.send_error(426)

    def do_POST(self):
        self.rfile.read(int(self.headers['content-length']))
        self.send_response(200)
        self.send_header('Connection', 'close')
        self.send_header('Content-Type', 'text/event-stream')
        self.end_headers()
        for event in _events():
            self.wfile.write(f'data: {json.dumps(event)}\n\n'.encode())


@pytest.mark.parametrize('websocket', [True, False], ids=['websocket', 'http-fallback'])
def test_codex_exec(tmp_path, websocket):
    import trustme
    from websockets.sync.server import serve

    home = tmp_path / 'Codex test'
    state = home / '.cost-xray'
    state.mkdir(parents=True)
    shutil.copyfile(pricing_map._BUNDLED, state / 'litellm_prices.json')
    ca = trustme.CA()
    certificate = home / 'local.pem'
    ca.cert_pem.write_to_path(certificate)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ca.issue_cert('127.0.0.1').configure_cert(tls)
    if websocket:
        server = serve(_websocket, '127.0.0.1', 0, ssl=tls)
        prefix = '/backend-api/codex'
    else:
        server = ThreadingHTTPServer(('127.0.0.1', 0), _Fallback)
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        prefix = '/v1'

    env = {key: value for key, value in os.environ.items() if key.upper() in {
        'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'PATH', 'PATHEXT', 'COMSPEC',
        'SYSTEMDRIVE', 'TIKTOKEN_CACHE_DIR',
    }}
    env.update(HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(home),
               LOCALAPPDATA=str(home), APPDATA=str(home), PYTHONUTF8='1',
               PYTHONPATH=str(Path(cli.__file__).resolve().parents[1]),
               CODEX_API_KEY='fixture-only-not-a-real-key', COST_XRAY_CODEX_EXE=_EXE,
               HTTPS_PROXY='http://127.0.0.1:1', HTTP_PROXY='http://127.0.0.1:1',
               NO_PROXY='localhost')
    with server:
        url = f'https://127.0.0.1:{server.socket.getsockname()[1]}'
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            proc = subprocess.run(
                [sys.executable, '-c', _DRIVER, str(certificate), url, prefix],
                env=env, cwd=home, capture_output=True, timeout=45,
                stdin=subprocess.DEVNULL,
            )
        finally:
            server.shutdown()
            thread.join(timeout=5)
    assert proc.returncode == 0, proc.stderr[-800:]
    assert b'fixture ok' in proc.stdout
    [session] = (state / 'sessions' / 'codex').glob('*/summary.json')
    data = json.loads(session.read_text(encoding='utf-8'))
    assert data['n_turns'] == 1
    assert Path(data['project']).samefile(home)
    assert data['bill'] > 0
    assert data['by_category']['Output|thinking']['tokens'] == pytest.approx(3)
    assert data['columns'] == pytest.approx(
        dict(cached=1200, fresh=8800, rewrote=0, output=20)
    )
    raw = (session.parent / 'raw.jsonl').read_text(encoding='utf-8')
    assert ('"transport": "websocket"' in raw) == websocket
    for p in session.parent.glob('*.json*'):
        assert env['CODEX_API_KEY'].encode() not in p.read_bytes()
