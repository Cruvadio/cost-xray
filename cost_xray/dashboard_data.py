"""Read-only, UI-independent usage and attribution for the local dashboard."""
from __future__ import annotations

import json
import math
import ntpath
import re
import stat
import sys
import threading
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from cost_xray import cost
from cost_xray.desktop import DesktopSource
from cost_xray.desktop_tools import tool_label


@dataclass(frozen=True, slots=True)
class Call:
    source: str
    project: str
    session: str
    turn: str
    index: int
    timestamp: float | None
    model: str
    fresh: int
    cached: int
    write: int
    output: int
    reasoning: int
    usd: float | None
    count: int = 1


_PARTIAL = 'Часть отчётов CLI не удалось прочитать полностью.'
_SUMMARY = 'Для части сессий CLI доступны только итоги.'
_PRICE = 'Для части вызовов цена неизвестна.'
_DETAILS = 'Для части вызовов детализация недоступна.'
_DESKTOP_WARNINGS = {
    'Unreadable files': 'Часть журналов Desktop недоступна.',
    'Partial sessions': 'В некоторых сессиях Desktop данные неполные.',
    'Sessions with unknown prices': _PRICE,
    'Tokenizer unavailable, estimating by character count': 'Токены оценены по числу символов.',
}
_OTHER = ('unattributed', 'Unobserved context', 'other')
_METRICS = ('fresh', 'cached', 'write', 'output', 'usd')
_ID = re.compile(r'[A-Za-z0-9_-][A-Za-z0-9_.-]{0,159}')
_MODEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,127}')


def _label(value, pattern=_ID, default=''):
    return value if isinstance(value, str) and pattern.fullmatch(value) else default


def _project(*values):
    for path in values:
        if not isinstance(path, str) or not path.isprintable():
            continue
        # Codex and the CLI may spell a single checkout with different separators.
        if re.match(r'^(?:[A-Za-z]:[\\/]|\\\\|//)', path):
            name = ntpath.normpath(path)
            if name.startswith('\\\\?\\UNC\\'):
                return '\\\\' + name[8:]
            if name.startswith('\\\\?\\') and re.match(r'^[A-Za-z]:\\', name[4:]):
                name = name[4:]
            if name[1:2] == ':':
                name = name[0].upper() + name[1:]
            return name
        if path.startswith('/'):
            return path
    return ''


def _timestamp(value):
    """CLI timestamps are normally seconds. Also accept ISO 8601 and subsecond epochs."""
    try:
        if isinstance(value, str):
            value = value.strip()
            try:
                value = float(value)
            except ValueError:
                dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                value = dt.timestamp()
        if type(value) in (float, int):
            for divisor in (1e9, 1e6, 1e3):
                if value >= divisor * 1e8:
                    value /= divisor
                    break
            if 0 < value < 253402300800:
                # Check the platform's local calendar range before charting/export.
                datetime.fromtimestamp(value)
                return float(value)
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _number(value):
    if type(value) in (int, float) and 0 <= value < 2**63:
        return value
    return None


def _stamp(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (not stat.S_ISREG(info.st_mode)
            or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise OSError
    return info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _directory(path):
    info = path.lstat()
    return (stat.S_ISDIR(info.st_mode)
            and not getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _read(path, warnings):
    try:
        with path.open('rb') as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                    if isinstance(row, dict):
                        yield row
                        continue
                except (ValueError, RecursionError):
                    pass
                warnings.add(_PARTIAL)
    except OSError:
        warnings.add(_PARTIAL)


def _document(path, warnings):
    try:
        value = json.loads(path.read_bytes())
        if isinstance(value, dict):
            return value
    except (OSError, ValueError, RecursionError):
        pass
    warnings.add(_PARTIAL)
    return {}


def _cli_call(source, project, sid, row, meta, index, *, summary=False):
    usage = row.get('columns' if summary else 'usage')
    if not isinstance(usage, dict) or not ('fresh' in usage or 'output' in usage):
        return None
    counts = []
    for key in ('fresh', 'cached', 'rewrote', 'output', 'output_reasoning'):
        n = _number(usage.get(key, 0))
        if n is None or (not summary and int(n) != n):
            return None
        counts.append(round(n))
    if counts[-1] > counts[-2] or (summary and not any(counts)):
        return None
    ts = _timestamp(row.get('ts')) or _timestamp(row.get('timestamp'))
    if ts is None and (summary or meta.get('n_turns') == 1):
        first = _timestamp(meta.get('first_seen'))
        last = _timestamp(meta.get('last_seen'))
        if not summary or row.get('n_turns', meta.get('n_turns')) == 1:
            ts = last or first
        elif first and last and datetime.fromtimestamp(first).date() == datetime.fromtimestamp(last).date():
            ts = last
    model = _label(row.get('model') or meta.get('model'), _MODEL, 'unknown')
    models = row.get('by_model') if summary else None
    if isinstance(models, dict) and models:
        model = _label(next(iter(models)), _MODEL, 'unknown') if len(models) == 1 else 'mixed'
        priced = all(_label(m, _MODEL) and cost.known_rates(m) for m in models)
    else:
        priced = model != 'unknown' and cost.known_rates(model) is not None
    # CLI can store a fallback estimate even for a model absent from the catalog.
    bill = _number(row.get('bill')) if priced else None
    count = row.get('n_turns', meta.get('n_turns')) if summary else 1
    if type(count) is not int or not 1 <= count < 2**63:
        count = 1
    return Call(source, project, sid, 'Сводка' if summary else str(index), index, ts,
                model, *counts, float(bill) if bill is not None else None, count)


def _cli_report(folder, stamp):
    warnings = set()
    summary = _document(folder / 'summary.json', warnings) if stamp[0] else {}
    meta = _document(folder / 'meta.json', warnings) if stamp[1] else {}
    meta.setdefault('n_turns', summary.get('n_turns'))
    sid = _label(summary.get('session_id')) or _label(meta.get('session_id')) or _label(folder.name)
    if not sid:
        return [], {_PARTIAL}
    project = _project(summary.get('project'), meta.get('project'), meta.get('cwd'))
    source = folder.parent.name
    calls = {}
    if stamp[2]:
        for i, row in enumerate(_read(folder / 'derived.jsonl', warnings)):
            turn = row.get('turn', i)
            if type(turn) is not int or not 0 <= turn < 2**63:
                warnings.add(_PARTIAL)
                continue
            call = _cli_call(source, project, sid, row, meta, turn + 1)
            if call:
                calls[turn] = call
            else:
                warnings.add(_PARTIAL)
    if not calls:
        fallback = _cli_call(source, project, sid, summary, meta, 1, summary=True)
        if fallback:
            return [fallback], warnings | {_SUMMARY}
    if (_number(summary.get('n_turns')) or 0) > len(calls):
        warnings.add(_PARTIAL)
    return [calls[k] for k in sorted(calls)], warnings


def _desktop_calls(session):
    sid = _label(session['id'])
    if not sid:
        return
    project = _project(session['project'])
    for index, row in enumerate(session['calls'], 1):
        yield Call('desktop', project, sid, _label(row['turn'], default=str(index)), index,
                   _timestamp(row['timestamp']), _label(row['model'], _MODEL, 'unknown'),
                   row['fresh'], row['cached'], 0, row['output'], row['reasoning'], row['usd'])


def _desktop_snapshot(source, warnings):
    try:
        data = source.snapshot()
    except (OSError, ValueError, RecursionError, EOFError):
        warnings.add(_DESKTOP_WARNINGS['Unreadable files'])
        return []
    for warning in data['warnings']:
        label = _DESKTOP_WARNINGS.get(warning.partition(':')[0])
        if label:
            warnings.add(label)
    return data['sessions']


def _event_key(event):
    bucket = event.get('bucket')
    if bucket in ('schema', 'system', 'text') and event.get('skill'):
        return 'instructions', 'Skills', 'message' if bucket == 'text' else 'schema'
    if bucket == 'system':
        return 'instructions', 'System', 'message'
    if bucket in ('schema', 'tool_use', 'tool_result'):
        part = {'schema': 'schema', 'tool_use': 'arguments', 'tool_result': 'result'}[bucket]
        return *tool_label({'name': event.get('tool')}), part
    if bucket == 'thinking':
        return 'conversation', 'Reasoning', 'reasoning'
    if bucket == 'text':
        role = event.get('role')
        name = 'Assistant' if event.get('zone') == 'output' or role == 'assistant' else (
            'User' if role == 'user' else 'Other messages')
        return 'conversation', name, 'message'
    return _OTHER


def _weights(rows, desktop=False):
    weights = defaultdict(lambda: dict.fromkeys(_METRICS, 0))
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict):
            continue
        key = (row['category'], row['name'], row['part']) if desktop else _event_key(row)
        for metric in _METRICS:
            field = 'rewrote' if metric == 'write' else metric
            weights[key][metric] += _number(row.get(field)) or 0
    return weights


def _distribute(call, weights, result):
    """Round calibrated event boundaries once per call, preserving each measured total."""
    for metric in _METRICS:
        target = getattr(call, metric)
        if target is None:
            continue
        values = {k: v[metric] for k, v in weights.items() if v[metric]}
        total = sum(values.values())
        if total < target and not math.isclose(total, target, abs_tol=1e-12):
            values[_OTHER] = values.get(_OTHER, 0) + target - total
            total = target
        if not total:
            continue
        position = end = 0
        for i, (key, n) in enumerate(values.items(), 1):
            position += n
            next_end = target if i == len(values) else min(target, position / total * target)
            if metric != 'usd':
                next_end = round(next_end)
            if next_end != end:
                result[key][metric] += next_end - end
            end = next_end


class DashboardSource:
    """Both optional roots point at the corresponding sessions directory."""

    def __init__(self, cli_root: Path | None = None, desktop_root: Path | None = None):
        self.cli_root = Path(cli_root) if cli_root else Path.home() / '.cost-xray' / 'sessions'
        self._desktop = DesktopSource(desktop_root, limit=sys.maxsize)
        self._detail_source = None
        self._cache = {}
        self._folders = {}
        self._detail_cache = {}
        self._lock = threading.Lock()

    def snapshot(self) -> tuple[list[Call], list[str]]:
        with self._lock:
            warnings = set()
            cli, cache, folders = {}, {}, {}
            for agent in ('claude', 'codex'):
                root = self.cli_root / agent
                try:
                    entries = list(root.iterdir()) if _directory(root) else []
                except FileNotFoundError:
                    continue
                except OSError:
                    warnings.add(_PARTIAL)
                    continue
                for d in entries:
                    try:
                        if not _directory(d):
                            continue
                        stamp = tuple(_stamp(d / name) for name in
                                      ('summary.json', 'meta.json', 'derived.jsonl'))
                    except OSError:
                        warnings.add(_PARTIAL)
                        continue
                    saved = self._cache.get(d)
                    if not saved or saved[0] != stamp:
                        saved = stamp, *_cli_report(d, stamp)
                    cache[d] = saved
                    _, calls, issues = saved
                    warnings.update(issues)
                    if calls:
                        key = agent, calls[0].session
                        if (key not in cli or len(calls) > len(cli[key])
                                or (cli[key][0].turn == 'Сводка' and calls[0].turn != 'Сводка')):
                            cli[key], folders[key] = calls, d
            self._cache, self._folders = cache, folders
            calls = [c for group in cli.values() for c in group]
            for session in _desktop_snapshot(self._desktop, warnings):
                calls.extend(_desktop_calls(session))
            if any(c.usd is None for c in calls):
                warnings.add(_PRICE)
            return calls, sorted(warnings)

    def _parts(self, source, sid, warnings):
        if source == 'desktop':
            if not self._detail_source or not self._detail_source.accepts(sid):
                self._detail_source = self._desktop.with_details(thread_ids={sid})
            for report in _desktop_snapshot(self._detail_source, warnings):
                if report['id'] == sid:
                    return {c: _weights(row.get('breakdown'), True)
                            for c, row in zip(_desktop_calls(report), report['calls'], strict=True)}
            return {}
        folder = self._folders.get((source, sid))
        if folder is None:
            return {}
        stamp, calls, _ = self._cache[folder]
        if not stamp[2] or calls[0].turn == 'Сводка':
            return {}
        key = folder, stamp
        if key not in self._detail_cache:
            path = folder / 'derived.jsonl'
            try:
                if _stamp(path) != stamp[2]:
                    return {}
            except OSError:
                return {}
            by_turn = {call.index - 1: call for call in calls}
            parts = {}
            for i, row in enumerate(_read(path, warnings)):
                turn = row.get('turn', i)
                if type(turn) is int and turn in by_turn:
                    parts[by_turn[turn]] = _weights(row.get('events'))
            self._detail_cache = {key: parts}
        return self._detail_cache[key]

    def details(self, calls: list[Call]) -> tuple[list[dict], list[str]]:
        if not calls:
            return [], []
        sessions = {(c.source, c.session) for c in calls}
        if len(sessions) != 1:
            return [], ['Выберите вызовы одной сессии.']
        warnings = set()
        with self._lock:
            parts = self._parts(*sessions.pop(), warnings)
        # Keep priced and unpriced contributions separate, even for the same tool.
        priced = defaultdict(lambda: dict.fromkeys(_METRICS, 0))
        unknown = defaultdict(lambda: dict.fromkeys(_METRICS, 0))
        for call in dict.fromkeys(calls):
            weights = parts.get(call)
            if not weights:
                warnings.add(_DETAILS)
            _distribute(call, weights or {}, unknown if call.usd is None else priced)
        rows = []
        for group in (priced, unknown):
            for (category, name, part), metrics in group.items():
                metrics['usd'] = None if group is unknown else float(metrics['usd'])
                rows.append(dict(category=category, name=name, part=part, **metrics))
        if unknown:
            warnings.add(_PRICE)
        return rows, sorted(warnings)
