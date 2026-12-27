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
