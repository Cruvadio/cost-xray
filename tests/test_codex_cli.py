from __future__ import annotations

import json
import sys

import pytest

from cost_xray import addon, classify, codex_cli
from cost_xray.adapters import openai


@pytest.fixture
def local_config(tmp_path, monkeypatch):
    monkeypatch.setenv('CODEX_HOME', str(tmp_path))
    monkeypatch.setenv('COST_XRAY_CODEX_EXE', sys.executable)
    monkeypatch.delenv('OPENAI_BASE_URL', raising=False)
    monkeypatch.delenv('CODEX_API_KEY', raising=False)
    return tmp_path / 'config.toml'


def test_default_and_api_routes(local_config, monkeypatch):
    args = ['exec', '--sandbox', 'read-only', 'Hello & goodbye']
    command, host, path = codex_cli.prepare(args)
    assert command == [sys.executable, *args]
    assert host + path == 'https://chatgpt.com/backend-api/codex'
    command, host, path = codex_cli.prepare(['--api', *args])
    assert command == [sys.executable, *args]
    assert host + path == 'https://api.openai.com/v1'
    monkeypatch.setenv('CODEX_API_KEY', 'unit-test')
    assert codex_cli.prepare(args)[1:] == (host, path)
    assert not local_config.exists()


@pytest.mark.parametrize('args', [
    ['--profile', 'other'], ['--remote=ws://localhost'], ['--oss'],
    ['-c', 'openai_base_url="https://example.invalid"'],
    ['exec', '--config=model_provider="other"'],
])
def test_routing_overrides_are_rejected(local_config, args):
    with pytest.raises(ValueError):
        codex_cli.prepare(args)


@pytest.mark.parametrize('config', [
    'openai_base_url = "https://private.invalid/key"',
    'model_provider = "private"', 'chatgpt_base_url = "https://private.invalid"',
    'profile = "production"', 'openai_base_url = "broken',
])
def test_private_config_untouched(local_config, config):
    local_config.write_text(config, encoding='utf-8')
    with pytest.raises(ValueError) as err:
        codex_cli.prepare([])
    assert 'private.invalid' not in str(err.value)
    assert local_config.read_text(encoding='utf-8') == config


def test_private_environment_untouched(local_config, monkeypatch):
    monkeypatch.setenv('OPENAI_BASE_URL', 'https://private.invalid/key')
    with pytest.raises(ValueError, match='unsupported'):
        codex_cli.prepare(['--api'])


def _start(text, **overrides):
    return {'type': 'response.create', 'model': 'gpt-5-codex', 'input': [
        {'type': 'message', 'role': 'user',
         'content': [{'type': 'input_text', 'text': text}]}
    ], **overrides}


def _done(rid):
    return {'type': 'response.completed', 'response': {
        'id': rid, 'usage': {'input_tokens': 100, 'output_tokens': 2},
        'output': [{'type': 'message', 'role': 'assistant', 'content': 'answer'}],
    }}


def _ws(*frames):
    return [{'transport': 'websocket', 'frame': f} for f in frames]


def _http(text, rid):
    return {'path': '/v1/responses', 'request': _start(text),
            'response': {'streaming': True, 'events': [_done(rid)]}}


def test_preflight_retry_full_snapshot_and_detail_indices():
    records = [
        *_ws(_start('warm', generate=False), _done('preflight'),
             _start('retry'), {'type': 'error'}, _start('one'), _done('one'),
             _start('two', previous_response_id='one'), _done('two')),
        _http('duplicate after reconnect', 'two'), _http('full history', 'three'),
        *_ws(_start('incomplete')),
    ]
    turns = openai.iter_turns(records)
    assert [len(t['input']) for t in turns] == [1, 3, 1]
    assert openai.session_name(records) == 'one'
    assert openai.locate(records, {'turn': 2, 'msg': 0, 'block': 0})['text'] == 'full history'


def test_websocket_snapshot_after_reconnect():
    frames = _ws(_start('first'), _done('first'), _start('second'), _done('second'))
    frames[2]['snapshot'] = True
    assert len(openai.iter_turns(frames)[1]['input']) == 1


@pytest.mark.parametrize('output', [
    [],
    [{'type': 'reasoning', 'summary': []}],
    [{'type': 'message', 'role': 'assistant', 'content': 'answer'}],
])
def test_incomplete_response_preserves_unseen_usage(output):
    usage = dict(input_tokens=10, output_tokens=20,
                 output_tokens_details={'reasoning_tokens': 3})
    end = {'type': 'response.incomplete', 'response': dict(usage=usage, output=output)}
    [turn] = openai.iter_turns(_ws(_start(''), end))
    events = openai.to_events(turn)
    result = classify.reconcile_turn(events, openai.usage(turn), 'gpt-5-codex')
    assert result['columns']['fresh'] == 10
    assert result['columns']['output'] == pytest.approx(20)
    assert result['by_category']['Output', 'thinking']['tokens'] == pytest.approx(3)
    raw = sum(e['tokens'] for e in events if e['zone'] == 'output')
    assert result['recon']['approx']['raw_output'] == raw


def test_codex_json_response_and_capture_scope(tmp_path, monkeypatch, make_flow):
    monkeypatch.setattr(addon, 'SESSIONS', tmp_path)
    monkeypatch.setattr(addon, '_enqueue', lambda job: None)
    flow = make_flow(
        body={'input': 'hello', 'password': 'secret-test'},
        req_headers={'thread-id': 'test-thread', 'authorization': 'secret-test'},
        path='/v1/responses?token=secret-test',
        resp_text=json.dumps({**_done('test')['response'], 'token': 'secret-test'}),
    )
    flow.metadata = {'cost_xray.codex': True}
    addon.request(flow)
    addon.response(flow)
    raw = (tmp_path / 'codex' / 'test-thread' / 'raw.jsonl').read_text(encoding='utf-8')
    assert 'secret-test' not in raw
    records = [json.loads(raw)]
    assert openai.session_name(records) == 'hello'
    assert openai.iter_turns(records)[0]['usage']['input_tokens'] == 100
    for path in ('/v1/models', '/v1/responses/compact', '/other/responses', '/login'):
        flow.request.path = path
        assert not addon._matched(flow)
