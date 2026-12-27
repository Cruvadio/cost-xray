from __future__ import annotations

import csv
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from cost_xray.dashboard import dollars, export_csv, grouped, in_period, series, summarize
from cost_xray.dashboard_data import Call

_START = datetime(2026, 1, 1)
_TODAY = _START.date()
_CALL = Call('desktop', r'C:\Код\Тест', 'sid', 'turn', 1, _START.timestamp(),
             'model', 40, 50, 10, 4, 3, 0.1234)


def test_period_uses_local_midnights_and_only_all_includes_undated():
    yesterday = replace(_CALL, timestamp=_CALL.timestamp - 1)
    boundary = replace(_CALL, timestamp=(_START - timedelta(days=6)).timestamp())
    missing = replace(_CALL, timestamp=None)
    records = [_CALL, yesterday, boundary, missing]
    assert in_period(records, _TODAY, 1) == [_CALL]
    assert in_period(records, _TODAY, 7) == records[:3]
    assert in_period(records, _TODAY, 0) == records


def test_cached_writes_are_input_and_reasoning_is_already_in_output():
    second = replace(_CALL, source='codex', usd=None)
    summary = summarize([_CALL, second])
    assert (summary.total, summary.cache_ratio, summary.reasoning) == (208, 0.5, 6)
    assert (summary.price, summary.missing) == ('$0,12*', 1)
    assert summary.sessions == len(grouped([_CALL, second], 'session')) == 2
    assert len(grouped([_CALL, second], 'project')) == 1
    assert summarize([second]).price == '—'
    assert summarize([]).price == '$0,00'
    assert summarize([replace(_CALL, turn='Сводка', count=37)]).calls == 37
    assert dollars(0.00001) == '< $0,0001'


@pytest.mark.parametrize(('days', 'size'), [(1, 24), (7, 7), (30, 30)])
def test_series_includes_idle_periods_and_excludes_missing_time(days, size):
    records = [_CALL, replace(_CALL, timestamp=None), replace(_CALL, source='claude')]
    chart = series(records, _TODAY, days)
    assert len(chart) == size
    assert [b.values for b in chart if b.values] == [{'desktop': 0.1234, 'claude': 0.1234}]
    chart = series(records, _TODAY, days, by_tokens=True)
    assert sum(sum(b.values.values()) for b in chart) == 208


def test_series_all_history_bounded_without_losing_the_first_day():
    older = replace(_CALL, timestamp=(_START - timedelta(days=460)).timestamp())
    chart = series([older, _CALL], _TODAY, 0)
    assert 2 <= len(chart) <= 30
    assert chart[0].values == chart[-1].values == {'desktop': 0.1234}


def test_unknown_price_is_not_zero_in_the_chart_tooltip():
    unknown = replace(_CALL, source='codex', usd=None)
    mixed = series([_CALL, unknown], _TODAY, 7)[-1]
    assert mixed.amount(False) == '$0,12*'
    assert mixed.amount(False, 'codex') == '—'
    assert mixed.amount(False, 'desktop') == '$0,12'
    assert series([unknown], _TODAY, 7)[-1].amount(False) == '—'
    assert series([unknown], _TODAY, 7, True)[-1].amount(True) == '104'


def test_csv_utf8_separators_and_formula_escaping(tmp_path):
    path = tmp_path / 'тест.csv'
    export_csv(path, [replace(_CALL, session='  =1+1', project='C:/пример;проекта', model='@test',
                              usd=None, timestamp=None)])
    with path.open(encoding='utf-8-sig', newline='') as stream:
        header, row = csv.reader(stream, delimiter=';')
    assert len(header) == len(row)
    assert row[:4] == ['', 'Codex Desktop', 'C:/пример;проекта', "'  =1+1"]
    assert row[7] == "'@test"
    assert row[-1] == ''
