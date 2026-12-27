"""Read local Codex Desktop usage without copying transcripts to the proxy store."""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID

from cost_xray.cost import known_rates

if TYPE_CHECKING:
    from cost_xray.desktop_breakdown import Attribution

_COUNTERS = ('input_tokens', 'cached_input_tokens', 'output_tokens',
             'reasoning_output_tokens', 'cache_write_input_tokens')
_ORIGINS = {'codex_desktop', 'codex_work_desktop'}
_USAGE_KEYS = (b'"session_meta"', b'"turn_context"', b'"token_usage_record"', b'"token_count"')
_DETAIL_KEYS = (*_USAGE_KEYS, b'"response_item"', b'"compacted"', b'"item_completed"')


def _price(row, rate):
    if rate is None:
        return None
    return (row['fresh'] * rate['input'] + row['cached'] * rate['cache_read']
            + row['output'] * rate['output']) / 1_000_000


def totals(calls):
    result = dict.fromkeys(('fresh', 'cached', 'output', 'reasoning'), 0)
    count, usd = 0, 0.0
    for call in calls:
        count += 1
        for key in result:
            result[key] += call[key]
        usd = None if usd is None or call['usd'] is None else usd + call['usd']
    return dict(result, usd=usd, count=count)


def _counts(usage):
    if not isinstance(usage, dict) or not {'input_tokens', 'output_tokens'} <= usage.keys():
        return None
    values = tuple(usage.get(key, 0) for key in _COUNTERS)
    if any(type(n) is not int or n < 0 or n >= 2**63 for n in values):
        return None
    if values[1] > values[0] or values[3] > values[2]:
        return None
    return values


def _text(value):
    return value if isinstance(value, str) else ''


@dataclass
class _Usage:
    """Only numeric usage and display metadata survive a read."""
    sid: str = ''
    project: str = ''
    model: str = ''
    turn: str = ''
    seen: set = field(default_factory=set)
    records: list = field(default_factory=list)
    legacy: list = field(default_factory=list)
    previous: tuple = (0,) * len(_COUNTERS)
    expected: tuple | None = None
    damaged: bool = False
    offset: int = 0
    stamp: tuple = ()
    attribution: Attribution | None = None

    def read(self, stream, source):
        keys = _DETAIL_KEYS if source.details else _USAGE_KEYS
        while True:
            line = stream.readline()
            if not line:
                return
            if not line.endswith(b'\n') and not line.rstrip().endswith(b'}'):
                # Revisit a partially appended line on the next poll.
                return
            self.offset += len(line)
            # Only the opt-in breakdown reader needs messages and tool results.
            if not any(key in line[:256] for key in keys):
                continue
            try:
                entry = json.loads(line)
            except (ValueError, RecursionError):
                if not line.endswith(b'\n'):
                    self.offset -= len(line)
                    return
                self.damaged = True
                continue
            if not isinstance(entry, dict) or not isinstance(entry.get('payload'), dict):
                continue
            kind, data = entry.get('type'), entry['payload']
            if kind == 'session_meta' and not self.sid:
                origin = _text(data.get('originator')).strip().lower().replace(' ', '_')
                sid = _text(data.get('id') or data.get('session_id'))
                if origin not in _ORIGINS or not sid or not source.accepts(sid):
                    return
                self.sid = sid
                self.project = _text(data.get('cwd'))
                if source.details:
                    from cost_xray.desktop_breakdown import Attribution
                    self.attribution = Attribution(data)
            elif self.sid:
                self._consume(kind, data, _text(entry.get('timestamp')))

    def _consume(self, kind, data, timestamp):
        if kind == 'turn_context':
            self.model = _text(data.get('model'))
            self.turn = _text(data.get('turn_id'))
            self.project = self.project or _text(data.get('cwd'))
        elif kind == 'response_item' and self.attribution:
            self.attribution.item(data)
        elif kind == 'compacted' and self.attribution:
            self.attribution.compact(data)
        elif kind == 'event_msg' and data.get('type') == 'item_completed' and self.attribution:
            if (data.get('thread_id') in (self.sid, None)
                    and (not self.turn or data.get('turn_id') in (self.turn, None))):
                self.attribution.completed(data.get('item'))
        elif kind == 'token_usage_record':
            if data.get('thread_id') not in (self.sid, None):
                return
            rid = _text(data.get('response_id'))
            if rid and rid in self.seen:
                return
            values = _counts(data.get('usage'))
            if values is None:
                self.damaged = True
                return
            if rid:
                self.seen.add(rid)
            self.expected = _counts(data.get('thread_token_usage'))
            model = _text(data.get('model')) or self.model
            turn = _text(data.get('turn_id')) or self.turn
            parts = None
            if self.attribution:
                # Some versions emit the legacy counter before the first record.
                if self.legacy and self.legacy[-1][3] == values and not self.attribution.pending:
                    parts = self.legacy[-1][4]
                else:
                    parts = self.attribution.finish(values)
            self.records.append((timestamp, turn, model, values, parts))
            self.legacy.clear()
        elif kind == 'event_msg' and data.get('type') == 'token_count' and not self.records:
            info = data.get('info')
            if not isinstance(info, dict):
                return
            current = _counts(info.get('total_token_usage'))
            if current is None:
                self.damaged = True
                return
            if current == self.previous:
                return
            delta = tuple(n - old for n, old in zip(current, self.previous, strict=True))
            if min(delta) < 0 or delta[1] > delta[0] or delta[3] > delta[2]:
                self.damaged = True
                return
            self.previous = current
            parts = self.attribution.finish(delta) if self.attribution else None
            self.legacy.append((timestamp, self.turn, self.model, delta, parts))

    def report(self, prices):
        calls = []
        for timestamp, turn, model, values, parts in self.records or self.legacy:
            inp, cached, output, reasoning, writes = values
            rate = prices(model) if model and not writes else None
            call = dict(timestamp=timestamp, turn=turn or str(len(calls) + 1),
                        model=model or 'unknown', fresh=inp - cached, cached=cached,
                        output=output, reasoning=reasoning)
            call['usd'] = _price(call, rate)
            if parts is not None:
                call['breakdown'] = [dict(p, usd=_price(p, rate)) for p in parts]
            calls.append(call)
        summary = totals(calls)
        incomplete = self.damaged
        if self.expected:
            actual = (summary['fresh'] + summary['cached'], summary['cached'],
                      summary['output'], summary['reasoning'])
            incomplete |= actual != self.expected[:4]
        return dict(id=self.sid, project=self.project, source='records' if self.records else 'totals',
                    calls=calls, totals=summary, incomplete=incomplete)


@contextmanager
def _compressed(path):
    if sys.version_info >= (3, 14):
        from compression import zstd
    else:
        from backports import zstd
    try:
        with zstd.open(path, 'rb') as stream:
            yield stream
    except zstd.ZstdError as exc:
        raise OSError('Invalid compressed session') from exc


class DesktopSource:
    """Follow recent Desktop rollouts; avoid rereading unchanged files."""

    def __init__(self, root=None, *, limit=20, thread=None, details=False, thread_ids=None):
        home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
        self.root = Path(root) if root else home / 'sessions'
        self.limit = limit
        self.thread = thread
        self.details = details
        self.thread_ids = thread_ids
        self._files = {}
        self._lock = threading.Lock()

    def accepts(self, sid):
        return ((not self.thread or self.thread == sid)
                and (self.thread_ids is None or sid in self.thread_ids))

    def with_details(self, *, thread_ids):
        """Create a separate, opt-in cursor restricted to the selected chats."""
        selected = frozenset(sid for sid in thread_ids if self.accepts(sid))
        return DesktopSource(self.root, limit=self.limit, thread=self.thread,
                             details=True, thread_ids=selected)

    def _read(self, path, stamp):
        state = self._files.get(path)
        if state and state.stamp == stamp:
            return state
        if path.suffix == '.zst':
            state = _Usage()
            with _compressed(path) as stream:
                state.read(stream, self)
        else:
            if (not state or not state.sid or stamp[0] != state.stamp[0]
                    or stamp[1] <= state.stamp[1]):
                state = _Usage()
            with path.open('rb') as stream:
                stream.seek(state.offset)
                state.read(stream, self)
        state.stamp = stamp
        self._files[path] = state
        return state

    def snapshot(self):
        with self._lock:
            return self._snapshot()

    def _snapshot(self):
        warnings = Counter()
        paths = {}
        pattern = f'rollout-*{self.thread or ""}.jsonl*'
        for path in self.root.glob(f'????/??/??/{pattern}'):
            if not path.name.endswith(('.jsonl', '.jsonl.zst')) or path.is_symlink():
                continue
            if self.thread_ids is not None and not any(
                path.name.split('.jsonl')[0].endswith(sid) for sid in self.thread_ids
            ):
                continue
            try:
                st = path.stat()
                paths[path] = st.st_ino, st.st_size, st.st_mtime_ns
            except OSError:
                warnings['Unreadable files'] += 1
        sessions = {}
        prices = lru_cache(maxsize=128)(known_rates)
        visited = set()
        for path in sorted(paths, key=lambda p: paths[p][2], reverse=True):
            visited.add(path)
            try:
                state = self._read(path, paths[path])
            except (OSError, EOFError, ImportError):
                self._files.pop(path, None)
                warnings['Unreadable files'] += 1
                continue
            if not state.sid or state.sid in sessions:
                continue
            report = state.report(prices)
            if report['incomplete']:
                warnings['Partial sessions'] += 1
            if report['totals']['usd'] is None:
                warnings['Sessions with unknown prices'] += 1
            sessions[state.sid] = report
            if self.thread or len(sessions) >= self.limit:
                break
        self._files = {p: state for p, state in self._files.items() if p in visited}
        if not sessions:
            warnings['No matching Desktop sessions'] = 1
        snapshot = {'sessions': list(sessions.values()),
                    'warnings': [f'{text}: {n}' for text, n in warnings.items()]}
        if self.details:
            from cost_xray.analyze import TOKENIZER
            snapshot['attribution'] = dict(estimated=True, tokenizer=TOKENIZER, cache='prefix')
            if TOKENIZER == 'chars/4':
                snapshot['warnings'].append('Tokenizer unavailable, estimating by character count')
        return snapshot


def main(args):
    parser = argparse.ArgumentParser(prog='cx desktop', description=__doc__)
    parser.add_argument('--thread', type=UUID, help='Show one Desktop thread by UUID')
    parser.add_argument('--limit', type=int, default=20, help='Recent sessions (default 20)')
    parser.add_argument('--json', action='store_true', help='Print one snapshot and exit')
    parser.add_argument('--details', action='store_true',
                        help='Estimate instruction and tool costs from message content with --json')
    options = parser.parse_args(args)
    if options.limit < 1:
        parser.error('--limit must be positive')
    if options.details and not options.json:
        parser.error('Use --details with --json or press b in the Desktop view')
    source = DesktopSource(limit=options.limit, thread=str(options.thread) if options.thread else None,
                           details=options.details)
    if options.json:
        print(json.dumps(source.snapshot(), ensure_ascii=True))
    else:
        from cost_xray.tui_app import XrayApp
        XrayApp(desktop=source).run()
    return 0
