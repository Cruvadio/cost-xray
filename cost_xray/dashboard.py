"""Local-calendar reporting for the Windows dashboard."""
from __future__ import annotations

import csv
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from cost_xray.dashboard_data import Call

SOURCES = {'desktop': 'Codex Desktop', 'codex': 'Codex CLI', 'claude': 'Claude Code'}
MONTHS = 'янв фев мар апр май июн июл авг сен окт ноя дек'.split()


def number(value):
    return f'{round(value):,}'.replace(',', '\u202f')


def compact(value):
    for unit, name in ((10**9, 'млрд'), (10**6, 'млн'), (1000, 'тыс.')):
        if value >= unit:
            digits = f'{value / unit:.2f}'.rstrip('0').rstrip('.')
            return digits.replace('.', ',') + ' ' + name
    return number(value)


def dollars(value):
    if value is None:
        return '—'
    if 0 < value < 0.0001:
        return '< $0,0001'
    precision = 4 if 0 < value < 0.01 else 2
    return '$' + f'{value:,.{precision}f}'.replace(',', '\u202f').replace('.', ',')


def local_day(stamp):
    return datetime.fromtimestamp(stamp).date() if stamp is not None else None


def in_period(calls, today, days):
    if not days:
        return list(calls)
    since = today - timedelta(days=days - 1)
    return [c for c in calls if c.timestamp is not None and since <= local_day(c.timestamp) <= today]


def tokens(c):
    return c.fresh + c.cached + c.write + c.output


@dataclass
class Summary:
    fresh: int
    cached: int
    write: int
    output: int
    missing: int
    cost: float | None
    sessions: int
    calls: int
    reasoning: int

    @property
    def total(self):
        return tokens(self)

    @property
    def cache_ratio(self):
        return self.cached / (self.total - self.output or 1)

    @property
    def price(self):
        suffix = '*' if self.missing and self.cost is not None else ''
        return dollars(self.cost) + suffix


def summarize(rows):
    missing = sum(c.usd is None for c in rows)
    known = sum(c.usd for c in rows if c.usd is not None)
    return Summary(
        sum(c.fresh for c in rows), sum(c.cached for c in rows),
        sum(c.write for c in rows), sum(c.output for c in rows),
        missing, None if rows and missing == len(rows) else known,
        len({(c.source, c.session) for c in rows}), sum(c.count for c in rows),
        sum(c.reasoning for c in rows),
    )


def grouped(calls, field):
    groups = defaultdict(list)
    for c in calls:
        key = (c.source, c.session) if field == 'session' else getattr(c, field)
        groups[key].append(c)
    return groups


@dataclass
class Bucket:
    label: str
    caption: str
    values: dict[str, float]
    missing: set[str] = field(default_factory=set)

    def amount(self, by_tokens, source=None):
        unknown = bool(self.missing) if source is None else source in self.missing
        known = bool(self.values) if source is None else source in self.values
        if unknown and not known:
            return '—'
        value = sum(self.values.values()) if source is None else self.values.get(source, 0)
        if by_tokens:
            return number(value)
        return dollars(value) + ('*' if unknown else '')


def series(calls: list[Call], today: date, days: int, by_tokens=False):
    """Produce adjacent local time buckets including idle days, bounded for long histories."""
    dated = [(datetime.fromtimestamp(c.timestamp), c) for c in calls if c.timestamp is not None]
    first = today - timedelta(days=days - 1) if days else min(
        (dt.date() for dt, _ in dated), default=today)
    span = max(1, (today - first).days + 1)
    if days == 1:
        buckets = [Bucket(f'{h:02d}', f'{h:02d}:00 – {h:02d}:59', {}) for h in range(24)]
    else:
        step = (span + 29) // 30
        buckets = []
        for i in range(0, span, step):
            start = first + timedelta(days=i)
            end = min(start + timedelta(days=step - 1), today)
            title = start.strftime('%d.%m.%Y')
            if start != end:
                title += ' – ' + end.strftime('%d.%m.%Y')
            buckets.append(Bucket(f'{start.day} {MONTHS[start.month - 1]}', title, {}))
    for dt, call in dated:
        if not first <= dt.date() <= today:
            continue
        i = dt.hour if days == 1 else (dt.date() - first).days // step
        if not by_tokens and call.usd is None:
            buckets[i].missing.add(call.source)
            continue
        values = buckets[i].values
        amount = tokens(call) if by_tokens else call.usd or 0
        values[call.source] = values.get(call.source, 0) + amount
    return buckets


def _safe(value):
    text = str(value)
    if text.lstrip().startswith(('=', '+', '-', '@')) or text.startswith(('\t', '\r', '\n')):
        return "'" + text
    return text


def export_csv(path, calls):
    """Only filtered usage records, including any summary-only rows."""
    with open(path, 'w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream, delimiter=';')
        writer.writerow(['Время', 'Источник', 'Проект', 'Сеанс', 'Ход', 'Вызов', 'Вызовов', 'Модель',
                         'Новый ввод', 'Кеш', 'Запись кеша', 'Вывод', 'Из них рассуждения', 'Оценка USD'])
        for c in calls:
            stamp = (datetime.fromtimestamp(c.timestamp).astimezone().isoformat(timespec='seconds')
                     if c.timestamp is not None else '')
            writer.writerow([stamp, SOURCES[c.source], _safe(c.project), _safe(c.session),
                             _safe(c.turn), c.index, c.count, _safe(c.model), c.fresh, c.cached, c.write,
                             c.output, c.reasoning, '' if c.usd is None else f'{c.usd:.9f}'])
