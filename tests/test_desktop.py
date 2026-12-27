from __future__ import annotations

import json
import os
import sys
from uuid import uuid4

import pytest

from cost_xray import cli, desktop


@pytest.fixture(autouse=True)
def prices(monkeypatch):
    rates = {'input': 2, 'cache_read': 0.5, 'output': 10}
    monkeypatch.setattr(desktop, 'known_rates', lambda model: rates if model == 'test' else None)


def _line(kind, **fields):
    entry = dict(type=kind, timestamp='2026-12-27T17:10:01Z', payload=fields)
    return (json.dumps(entry) + '\n').encode()


def _log(root, *, origin='Codex Desktop', sid=None, filename='example'):
    sid = sid or str(uuid4())
    folder = root / '2026' / '12' / '27'
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f'rollout-{filename}-{sid}.jsonl'
    path.write_bytes(
        _line('session_meta', id=sid, originator=origin, source='vscode',
              cwd=r'I:\Work\Тест', base_instructions='PRIVATE')
        + _line('turn_context', turn_id='t1', model='test')
        + _line('response_item', text='PRIVATE')
        + _line('event_msg', type='user_message', message='PRIVATE')
    )
    return path, sid


def _usage(n=1):
    return dict(input_tokens=100 * n, cached_input_tokens=20 * n, output_tokens=5 * n,
                reasoning_output_tokens=2 * n, total_tokens=105 * n)


def _legacy(n):
    return _line('event_msg', type='token_count', info={'total_token_usage': _usage(n)})


def _record(sid, rid='r1', **kwargs):
    return _line('token_usage_record', thread_id=sid, response_id=rid,
                 usage=kwargs.pop('usage', _usage()), **kwargs)


def _append(path, data):
    with path.open('ab') as stream:
        stream.write(data)


def test_current_format_dedup_filter_and_cost(tmp_path):
    path, sid = _log(tmp_path)
    _append(path, _legacy(1) + _record(sid) * 2 + _record('parent', 'foreign')
            + _legacy(1) + _record(sid, 'r2', turn_id='t2', thread_token_usage=_usage(2)))
    other, oid = _log(tmp_path, origin='codex_cli_rs')
    _append(other, _record(oid))
    snapshot = desktop.DesktopSource(tmp_path).snapshot()
    [session] = snapshot['sessions']
    assert snapshot['warnings'] == []
    assert session['source'] == 'records'
    assert session['project'] == r'I:\Work\Тест'
    assert session['totals'] == pytest.approx(dict(
        fresh=160, cached=40, output=10, reasoning=4, count=2, usd=0.00044,
    ))
    assert [c['turn'] for c in session['calls']] == ['t1', 't2']
    assert 'PRIVATE' not in json.dumps(snapshot)


def test_legacy_repeated_totals_and_partial_append(tmp_path):
    path, _ = _log(tmp_path, origin='codex_work_desktop')
    _append(path, _legacy(1) * 2 + _legacy(2)[:80])
    src = desktop.DesktopSource(tmp_path)
    first = src.snapshot()
    assert first['sessions'][0]['totals']['count'] == 1
    assert src.snapshot() == first
    _append(path, _legacy(2)[80:])
    [report] = src.snapshot()['sessions']
    assert report['source'] == 'totals'
    assert report['totals']['count'] == 2
    assert report['totals']['fresh'] == 160
    assert first['sessions'][0]['totals']['fresh'] == 80
    assert not report['incomplete']


def test_replacement_and_newest_copy(tmp_path):
    older, sid = _log(tmp_path)
    _append(older, _record(sid))
    os.utime(older, (100, 100))
    newest, _ = _log(tmp_path, sid=sid, filename='updated')
    _append(newest, _record(sid, usage=_usage(4)))
    source = desktop.DesktopSource(tmp_path)
    [report] = source.snapshot()['sessions']
    assert report['totals']['fresh'] == 320
    newest.write_bytes(older.read_bytes().replace(b'"input_tokens": 100', b'"input_tokens": 50')
                       .replace(b'"total_tokens": 105', b'"total_tokens": 55'))
    [report] = source.snapshot()['sessions']
    assert report['totals']['fresh'] == 30


def test_unknown_model_invalid_counts_or_mismatch(tmp_path):
    path, sid = _log(tmp_path)
    _append(path, _record(sid, usage={'input_tokens': True, 'output_tokens': 2})
            + _record(sid, 'r2', model='not-priced', thread_token_usage=_usage(2)))
    snapshot = desktop.DesktopSource(tmp_path).snapshot()
    [report] = snapshot['sessions']
    assert report['incomplete']
    assert report['totals']['usd'] is None
    assert report['totals']['count'] == 1
    assert len(snapshot['warnings']) == 2


def test_missing_record_is_marked_even_when_remaining_records_are_valid(tmp_path):
    path, sid = _log(tmp_path)
    _append(path, _record(sid, 'r2', thread_token_usage=_usage(2)))
    snapshot = desktop.DesktopSource(tmp_path).snapshot()
    [report] = snapshot['sessions']
    assert report['incomplete']
    assert snapshot['warnings'] == ['Partial sessions: 1']
    assert report['totals']['fresh'] == 80


def test_thread_filter_limit_and_json(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('CODEX_HOME', str(tmp_path))
    monkeypatch.delenv('COST_XRAY_LOCAL_COUNTS', raising=False)
    root = tmp_path / 'sessions'
    first, sid = _log(root)
    _append(first, _record(sid))
    os.utime(first, (100, 100))
    second, sid2 = _log(root)
    _append(second, _record(sid2))
    before = {p: p.read_bytes() for p in (first, second)}
    assert cli.main(['desktop', '--json', '--limit', '1']) == 0
    [session] = json.loads(capsys.readouterr().out)['sessions']
    assert session['id'] == sid2
    assert cli.main(['desktop', '--json', '--thread', sid]) == 0
    [session] = json.loads(capsys.readouterr().out)['sessions']
    assert session['id'] == sid
    assert before == {p: p.read_bytes() for p in (first, second)}
    assert 'COST_XRAY_LOCAL_COUNTS' not in os.environ
    with pytest.raises(SystemExit):
        cli.main(['desktop', '--thread', '*'])


def test_zstd(tmp_path):
    if sys.version_info >= (3, 14):
        from compression import zstd
    else:
        zstd = pytest.importorskip('backports.zstd')
    path, sid = _log(tmp_path)
    zipped = path.with_suffix('.jsonl.zst')
    zipped.write_bytes(zstd.compress(path.read_bytes() + _record(sid)))
    os.utime(path, (100, 100))
    [report] = desktop.DesktopSource(tmp_path).snapshot()['sessions']
    assert report['totals']['count'] == 1


def _item(kind, **kwargs):
    return _line('response_item', type=kind, **kwargs)


def _assert_balanced(call):
    sums = desktop.totals(call['breakdown'])
    for field in ('fresh', 'cached', 'output', 'reasoning', 'usd'):
        assert sums[field] == pytest.approx(call[field])
    assert all(min(p['fresh'], p['cached'], p['output']) >= 0 for p in call['breakdown'])


def test_details_opt_in_scoped_and_joined_across_appends(tmp_path):
    path, sid = _log(tmp_path)
    other, oid = _log(tmp_path)
    _append(other, _record(oid))
    _append(path, _item('additional_tools', tools=[
        dict(type='namespace', name='mcp__docs', tools=[
            dict(type='function', name='search', description='PRIVATE schema'),
        ]),
    ]) + _item('message', role='developer', content=[
        dict(type='input_text', text='PRIVATE developer'),
        dict(type='input_text', text='<tools>\n- mcp__files: PRIVATE server\n</tools>'),
    ]) + _item('message', role='user', content='# AGENTS.md instructions PRIVATE')
        + _item('message', role='user', content='PRIVATE message')
        + _item('function_call', namespace='mcp__docs', name='search', call_id='q',
                arguments='PRIVATE query') + _record(sid) * 2)
    source = desktop.DesktopSource(tmp_path)
    overview = source.snapshot()
    assert all('breakdown' not in s['calls'][0] for s in overview['sessions'])
    detailed = source.with_details(thread_ids={sid})
    data = detailed.snapshot()
    assert data['attribution']['estimated']
    [chat] = data['sessions']
    [first] = chat['calls']
    _assert_balanced(first)
    assert {p['name'] for p in first['breakdown'] if p['category'] == 'instructions'} == {
        'Base instructions', 'Developer', 'AGENTS.md',
    }
    parts = {p['part']: p for p in first['breakdown'] if p['name'] == 'mcp__docs__search'}
    assert parts['schema']['cached'] + parts['schema']['fresh'] > 0
    assert parts['arguments']['output'] == 3
    assert parts['arguments']['fresh'] == parts['arguments']['cached'] == 0
    assert parts['arguments']['invocations'] == 1
    assert any(p.get('server') == 'files' and p['part'] == 'schema' for p in first['breakdown'])

    packet = _item('function_call_output', call_id='q', output=[
        dict(type='input_text', text='PRIVATE result'),
    ]) + _item('message', role='assistant', content='PRIVATE final') + _record(sid, 'r2')
    _append(path, packet[:-8])
    assert detailed.snapshot() == data
    _append(path, packet[-8:])
    current = detailed.snapshot()
    [chat] = current['sessions']
    assert chat['calls'][0] == first
    last = chat['calls'][1]
    _assert_balanced(last)
    result = next(p for p in last['breakdown'] if p['part'] == 'result')
    assert (result['name'], result['server']) == ('mcp__docs__search', 'docs')
    assert result['fresh'] > 0
    assert not any(p['invocations'] for p in last['breakdown'])
    assert 'PRIVATE' not in json.dumps(current)
    assert 'PRIVATE' not in repr(detailed._files)
    assert current == source.with_details(thread_ids={sid}).snapshot()


def test_breakdown_cache_boundary_and_hidden_tokens(monkeypatch):
    from cost_xray import desktop_breakdown as db

    monkeypatch.setattr(db, 'ntok', lambda x: len(x or ''))
    trace = db.Attribution({'base_instructions': {'text': 'ABCD'}})
    trace.item(dict(type='message', role='user', content='123456'))
    trace.item(dict(type='reasoning', encrypted_content='Z' * 10000))
    trace.item(dict(type='message', role='assistant', content='abc'))
    rows = {p['name']: p for p in trace.finish((10, 7, 8, 5, 0))}
    assert rows['Base instructions']['cached'] == 4
    assert rows['User']['cached'] == rows['User']['fresh'] == 3
    assert rows['Assistant']['output'] == 3
    assert rows['Reasoning']['reasoning'] == rows['Reasoning']['output'] == 5
    assert len(rows) == 4
    # Apply the cached boundary after scaling an overlong reconstructed context.
    rows = trace.finish((3, 2, 0, 0, 0))
    assert sum(r['cached'] for r in rows) == 2
    assert sum(r['fresh'] for r in rows) == 1


def test_details_reset_history_on_compaction(tmp_path):
    path, sid = _log(tmp_path)
    _append(path, _item('custom_tool_call', name='exec', call_id='a',
                        input='await tools.exec_command({})')
            + _record(sid)
            + _item('custom_tool_call_output', call_id='a', output='PRIVATE' * 100)
            + _record(sid, 'r2')
            + _line('compacted', replacement_history=[
                dict(type='compaction', encrypted_content='PRIVATE' * 100),
                dict(type='function_call', name='retained', arguments='{}', call_id='b'),
            ])
            + _item('function_call_output', call_id='b', output='retained response')
            + _record(sid, 'r3', model='no-price'))
    [chat] = desktop.DesktopSource(tmp_path, details=True).snapshot()['sessions']
    first, second, third = chat['calls']
    for call in (first, second, third):
        _assert_balanced(call)
    assert any(p['name'] == 'exec_command' and p['part'] == 'result' for p in second['breakdown'])
    assert all(p['name'] != 'exec_command' for p in third['breakdown'])
    assert any(p['name'] == 'retained' and p['part'] == 'result' for p in third['breakdown'])
    assert any(p['category'] == 'unattributed' for p in third['breakdown'])
    assert not any(p['invocations'] or p['usd'] is not None for p in third['breakdown'])


@pytest.mark.parametrize('modern', [True, False])
def test_details_cli_legacy_repeated_totals_and_unknown_results(tmp_path, monkeypatch, capsys, modern):
    monkeypatch.setenv('CODEX_HOME', str(tmp_path))
    path, sid = _log(tmp_path / 'sessions')
    _append(path, _item('function_call_output', call_id='missing', output='PRIVATE')
            + _item('function_call', name='shell', call_id='c', arguments='PRIVATE')
            + _legacy(1) * 2 + (_record(sid) if modern else b''))
    before = path.read_bytes()
    assert cli.main(['desktop', '--json', '--details', '--thread', sid]) == 0
    out = capsys.readouterr().out
    assert 'PRIVATE' not in out
    [call] = json.loads(out)['sessions'][0]['calls']
    _assert_balanced(call)
    assert sum(p['invocations'] for p in call['breakdown']) == 1
    assert any(p['name'] == 'Unmatched tool result' for p in call['breakdown'])
    assert path.read_bytes() == before


def _completed(sid, kind, uid, **fields):
    return _line('event_msg', type='item_completed', thread_id=sid, turn_id='t1',
                 item=dict(type=kind, id=uid, **fields))


@pytest.mark.parametrize('mixed', [True, False])
def test_nested_metadata_resolves_only_at_matching_result(tmp_path, mixed):
    path, sid = _log(tmp_path)
    _append(path, _item('custom_tool_call', name='exec', call_id='wrapped',
                        input='await helper()') + _record(sid))
    source = desktop.DesktopSource(tmp_path, details=True)
    before = source.snapshot()
    mcp = _completed(sid, 'McpToolCall', 'child', server='my-server', tool='docs.search',
                     arguments={'query': 'PRIVATE'}, result='PRIVATE' * 1000)
    _append(path, mcp * 2 + _completed('other', 'FileChange', 'wrong'))
    if mixed:
        _append(path, _completed(sid, 'CommandExecution', 'other'))
    assert source.snapshot() == before
    _append(path, _item('custom_tool_call_output', call_id='wrapped', output='actual result')
            + _record(sid, 'r2'))
    snapshot = source.snapshot()
    assert snapshot == desktop.DesktopSource(tmp_path, details=True).snapshot()
    assert 'PRIVATE' not in json.dumps(snapshot)
    [chat] = snapshot['sessions']
    first, second = chat['calls']
    _assert_balanced(first)
    _assert_balanced(second)
    uses = {p['name']: p['invocations'] for p in first['breakdown'] if p['invocations']}
    method = 'mcp__my_server__docs_search'
    assert uses == ({method: 1, 'exec_command': 1} if mixed else {method: 1})
    expected = 'functions.exec' if mixed else method
    assert next(p['name'] for p in first['breakdown'] if p['part'] == 'arguments' and p['output']) == expected
    assert next(p['name'] for p in second['breakdown'] if p['part'] == 'result') == expected
    assert next(p['name'] for p in second['breakdown'] if p['part'] == 'arguments') == expected
    assert next(p['name'] for p in before['sessions'][0]['calls'][0]['breakdown']
                if p['invocations']) == 'functions.exec'


def test_parallel_wrappers_never_share_child_metadata(tmp_path):
    path, sid = _log(tmp_path)
    for cid in ('a', 'b'):
        _append(path, _item('custom_tool_call', name='exec', call_id=cid, input='helper()'))
    _append(path, _record(sid) + _completed(sid, 'FileChange', 'event'))
    for cid in ('b', 'a'):
        _append(path, _item('custom_tool_call_output', call_id=cid, output='content'))
    _append(path, _record(sid, 'r2'))
    [chat] = desktop.DesktopSource(tmp_path, details=True).snapshot()['sessions']
    assert {p['name'] for c in chat['calls'] for p in c['breakdown']
            if p['category'] == 'tools'} == {'functions.exec'}
