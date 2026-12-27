import json
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from cost_xray import pricing_map
from cost_xray.dashboard_data import Call, DashboardSource

_PROJECT = r'I:\Мои проекты\Тест'
_TS = 1_700_000_000
_USAGE = dict(fresh=7, cached=3, rewrote=2, output=5, output_reasoning=1)


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('USERPROFILE', str(tmp_path))
    monkeypatch.setenv('CODEX_HOME', str(tmp_path / 'desktop'))
    rates = dict(input_cost_per_token=2e-6, output_cost_per_token=1e-5,
                 cache_read_input_token_cost=5e-7)
    monkeypatch.setattr(pricing_map, 'load', lambda: {'test': rates})


@pytest.fixture
def source(tmp_path):
    return DashboardSource(tmp_path / 'cli', tmp_path / 'desktop')


def _line(**data):
    return json.dumps(data).encode() + b'\n'


def _turn(i=0, **updates):
    data = dict(turn=i, usage=_USAGE, ts=_TS + i, model='test', bill=0.25)
    return _line(**(data | updates))


def _cli(tmp_path, agent='codex', sid='example', rows=None, root='cli'):
    d = tmp_path / root / agent / sid
    d.mkdir(parents=True)
    (d / 'summary.json').write_bytes(_line(
        name='PRIVATE USER MESSAGE', project=_PROJECT, columns=_USAGE,
        n_turns=1, session_id=sid, by_model={'test': {}}, bill=0.25,
    ))
    (d / 'meta.json').write_bytes(_line(model='test', last_seen=_TS, n_turns=1))
    (d / 'derived.jsonl').write_bytes(rows if rows is not None else _turn())
    return d


def _desktop(root, sid='example', model='test'):
    d = root / '2026' / '12' / '27'
    d.mkdir(parents=True, exist_ok=True)
    path = d / f'rollout-2026-{sid}.jsonl'

    def line(kind, **fields):
        return _line(type=kind, payload=fields, timestamp='2023-11-14T22:13:20Z')

    record = line('token_usage_record', thread_id=sid, turn_id='t1', response_id='r1',
                  model=model, usage=dict(input_tokens=10, cached_input_tokens=3,
                                          output_tokens=5, reasoning_output_tokens=1))
    path.write_bytes(
        line('session_meta', id=sid, originator='Codex Desktop', cwd=_PROJECT)
        + line('response_item', type='message', role='user', content='PRIVATE USER TEXT')
        + line('response_item', type='function_call', name='mcp__test__search',
               arguments='PRIVATE ARGUMENT')
        + record * 2
    )
    return path


def _assert_totals(rows, calls):
    for metric in ('fresh', 'cached', 'write', 'output'):
        assert sum(r[metric] for r in rows) == sum(getattr(c, metric) for c in calls)
        assert all(type(r[metric]) is int and r[metric] >= 0 for r in rows)
    if all(c.usd is not None for c in calls):
        assert sum(r['usd'] for r in rows) == pytest.approx(sum(c.usd for c in calls))
    assert all(r.keys() == {'category', 'name', 'part', 'fresh', 'cached', 'write', 'output',
                            'usd'} for r in rows)


def test_default_roots_and_no_empty_desktop_warning(tmp_path):
    src = DashboardSource()
    assert src.snapshot() == ([], [])
    _desktop(tmp_path / 'desktop' / 'sessions')
    _cli(tmp_path, root='.cost-xray/sessions')
    calls, warnings = src.snapshot()
    assert not warnings
    assert {c.source for c in calls} == {'desktop', 'codex'}


def test_same_session_id_in_three_sources_and_no_raw(tmp_path, source, monkeypatch):
    _cli(tmp_path, rows=_turn() * 2)
    d = _cli(tmp_path, 'claude')
    (d / '.pruned').touch()
    _desktop(tmp_path / 'desktop')
    original = Path.open

    def safe_open(path, *args, **kwargs):
        assert path.name not in ('raw.jsonl', 'blocks.jsonl')
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', safe_open)
    calls, warnings = source.snapshot()
    assert not warnings and len(calls) == 3
    assert 'PRIVATE' not in repr(calls)
    assert set(calls) == {
        Call(agent, _PROJECT, 'example', '1', 1, _TS, 'test', 7, 3, 2, 5, 1, 0.25)
        for agent in ('claude', 'codex')
    } | {Call('desktop', _PROJECT, 'example', 't1', 1, _TS, 'test', 7, 3, 0, 5, 1, 0.0000655)}
    with pytest.raises(FrozenInstanceError):
        calls[0].fresh = 99
    assert source.details(calls)[0] == []
    assert source.details([]) == ([], [])


def test_more_than_twenty_desktop_sessions(tmp_path, source):
    for i in range(24):
        _desktop(tmp_path / 'desktop', f'sid-{i}')
    calls, warnings = source.snapshot()
    assert len(calls) == 24 and not warnings
    assert len({c.session for c in calls}) == 24


def test_windows_project_paths_are_consistent_between_sources(tmp_path, source):
    _desktop(tmp_path / 'desktop')
    d = _cli(tmp_path)
    (d / 'summary.json').write_bytes(_line(project='i:/Мои проекты/Тест/'))
    calls, _ = source.snapshot()
    assert len(calls) == 2 and {c.project for c in calls} == {_PROJECT}
    (d / 'summary.json').write_bytes(_line(project='\\\\?\\' + _PROJECT))
    calls, _ = source.snapshot()
    assert {c.project for c in calls} == {_PROJECT}


def test_summary_only_no_duplicate_and_no_session_name(tmp_path, source):
    d = _cli(tmp_path)
    (d / 'derived.jsonl').unlink()
    (d / '.pruned').touch()
    [call], warnings = source.snapshot()
    assert call == Call('codex', _PROJECT, 'example', 'Сводка', 1, _TS, 'test', 7, 3, 2, 5, 1, 0.25)
    assert warnings and 'PRIVATE' not in repr(warnings)
    rows, issues = source.details([call])
    assert issues and rows[0]['category'] == 'unattributed'
    _assert_totals(rows, [call])
    (d / 'derived.jsonl').write_bytes(_turn())
    [call], warnings = source.snapshot()
    assert not warnings and call.turn == '1'


def test_summary_over_multiple_days_cannot_be_charged_to_last_day(tmp_path, source):
    d = _cli(tmp_path, rows=b'')
    (d / 'summary.json').write_bytes(_line(
        session_id='example', n_turns=3, by_model={'test': {}, 'other': {}},
        columns=_USAGE, bill=1.5))
    (d / 'meta.json').write_bytes(_line(first_seen=_TS, last_seen=_TS + 86400))
    [call], _ = source.snapshot()
    assert call.model == 'mixed' and call.timestamp is None and call.usd is None
    assert call.count == 3


def test_loaded_claude_skill_is_an_instruction(tmp_path, source):
    skill = dict(bucket='text', role='user', tool='Skill', skill='private-name', fresh=7)
    _cli(tmp_path, agent='claude', rows=_turn(events=[skill]))
    calls, _ = source.snapshot()
    rows, _ = source.details(calls)
    assert any(r['category'] == 'instructions' and r['name'] == 'Skills' and r['fresh'] == 7 for r in rows)
    assert 'private-name' not in repr(rows)


def test_duplicate_report_copy_prefers_derived_data(tmp_path, source):
    _cli(tmp_path)
    duplicate = _cli(tmp_path, sid='copy', rows=b'')
    (duplicate / 'summary.json').write_bytes(_line(
        session_id='example', n_turns=1, columns=_USAGE, bill=1.5))
    [call], _ = source.snapshot()
    assert call.session == 'example' and call.turn == '1' and call.usd == 0.25


def test_partial_line_recovery_and_cache(tmp_path, source, monkeypatch):
    second = _turn(1)
    d = _cli(tmp_path, rows=_turn() + second[:42])
    [first], warnings = source.snapshot()
    assert warnings
    with monkeypatch.context() as patch:
        patch.setattr(Path, 'open', lambda *a, **k: pytest.fail('Reread unchanged CLI report'))
        assert source.snapshot() == ([first], warnings)
    with (d / 'derived.jsonl').open('ab') as stream:
        stream.write(second[42:])
    calls, warnings = source.snapshot()
    assert not warnings and [c.index for c in calls] == [1, 2]
    assert calls[0] == first
    (d / 'derived.jsonl').write_bytes(_turn(0, bill=1.5))
    [updated], warnings = source.snapshot()
    assert updated.usd == 1.5


@pytest.mark.parametrize('when', [
    _TS, _TS * 1000, str(_TS * 10**6), _TS * 10**9, '2023-11-15T01:13:20+03:00',
    '2023-11-14T22:13:20Z', '2023-11-14 22:13:20',
])
def test_cli_date_formats(tmp_path, source, when):
    _cli(tmp_path, rows=_turn(ts=when))
    [call], _ = source.snapshot()
    assert call.timestamp == _TS


def test_missing_call_date_uses_single_turn_metadata(tmp_path, source):
    d = _cli(tmp_path, rows=_turn(ts=None))
    (d / 'meta.json').write_bytes(_line(last_seen='2023-11-14T22:13:20Z'))
    [call], _ = source.snapshot()
    assert call.timestamp == _TS


@pytest.mark.parametrize('when', [None, False, 'invalid', float('nan'), -5, {}, 10**360])
def test_unknown_dates_and_unpriced_cli_estimate(tmp_path, source, when):
    d = _cli(tmp_path, rows=_turn(ts=when, model='unknown-model'))
    (d / 'meta.json').unlink()
    [call], warnings = source.snapshot()
    assert call.timestamp is None and call.usd is None
    assert warnings and 'unknown-model' not in repr(warnings)
    rows, _ = source.details([call])
    assert rows[0]['usd'] is None
    _assert_totals(rows, [call])


def test_partial_report_invalid_counts_and_unknown_desktop_price(tmp_path, source):
    d = _cli(tmp_path, rows=(
        b'broken\n' + _turn(1, usage={'fresh': True}) + _turn(2, usage={'output': -1})
        + _turn(3, usage={'fresh': 1.5}) + _turn(4, usage={'cached': 3})
        + _turn(5, usage={'output': 4, 'output_reasoning': 6}) + _turn(6)
    ))
    (d / 'summary.json').write_bytes(b'PRIVATE CORRUPT DATA')
    _desktop(tmp_path / 'desktop', model='unknown-model')
    calls, warnings = source.snapshot()
    assert len(calls) == 2 and 'PRIVATE' not in repr(warnings)
    assert {(c.source, c.index, c.usd) for c in calls} == {('codex', 7, 0.25), ('desktop', 1, None)}


def test_cli_attribution_filters_sensitive_fields_and_rounds_once(tmp_path, source):
    events = [
        dict(bucket='system', fresh=0.6, cached=2, usd=0.01),
        dict(bucket='schema', tool='mcp__a__search', fresh=1.6, cached=1, usd=0.01),
        dict(bucket='tool_use', tool='exec', fresh=1.5, rewrote=2, usd=0.03),
        dict(bucket='text', zone='input', role='user', fresh=1.3, content='PRIVATE', usd=0.04),
        dict(bucket='thinking', output=1, usd=0.04),
        dict(bucket='text', zone='output', output=4, usd=0.10),
        dict(bucket='tool_result', tool='PRIVATE data', fresh=2, usd=0.02),
    ]
    _cli(tmp_path, rows=_turn(events=events) + _turn(1, events=events))
    calls, _ = source.snapshot()
    rows, warnings = source.details([calls[1], calls[1]])
    assert not warnings and 'PRIVATE' not in repr(rows)
    assert {r['category'] for r in rows} == {'instructions', 'mcp', 'tools', 'conversation'}
    assert ('tools', 'functions.exec', 'arguments') in {
        (r['category'], r['name'], r['part']) for r in rows}
    _assert_totals(rows, calls[1:])
    combined, _ = source.details(calls)
    _assert_totals(combined, calls)


def test_incomplete_event_coverage(tmp_path, source):
    _cli(tmp_path, rows=_turn(events=[{'bucket': 'text', 'fresh': 3, 'usd': 0.01}]))
    calls, _ = source.snapshot()
    rows, _ = source.details(calls)
    _assert_totals(rows, calls)
    assert any(r['category'] == 'unattributed' and r['fresh'] == 4 for r in rows)


def test_same_group_with_partially_known_prices_preserves_known_value(tmp_path, source):
    _cli(tmp_path, rows=_turn() + _turn(1, model='unpriced'))
    calls, _ = source.snapshot()
    rows, _ = source.details(calls)
    _assert_totals(rows, calls)
    assert {row['usd'] for row in rows} == {0.25, None}


def test_desktop_details_are_scoped_and_never_return_arguments(tmp_path, source):
    _desktop(tmp_path / 'desktop')
    _desktop(tmp_path / 'desktop', 'other')
    calls, _ = source.snapshot()
    for call in calls:
        rows, warnings = source.details([call])
        _assert_totals(rows, [call])
        assert 'PRIVATE' not in repr((rows, warnings))
        assert any(r['category'] == 'mcp' and r['name'] == 'mcp__test__search' for r in rows)
        assert source._detail_source.thread_ids == {call.session}
