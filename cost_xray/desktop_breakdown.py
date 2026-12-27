"""Approximate Desktop attribution. Retain lengths and labels, never message bodies."""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from itertools import islice

from cost_xray.analyze import ntok
from cost_xray.desktop_tools import completed_tool, tool_label, tool_schemas

_UNKNOWN = ('unattributed', 'Unobserved context', 'other')
_REASON = ('conversation', 'Reasoning', 'reasoning')
_EXEC = ('tools', 'functions.exec')
_MCP_LINE = re.compile(r'^\s*[-*]?\s*(mcp__[A-Za-z0-9_.-]{1,160})\s*:')
_INSTRUCTIONS = (
    ('# AGENTS.md', 'AGENTS.md'),
    ('<user_instructions>', 'User instructions'),
    ('<environment_context>', 'Environment'),
    ('<permissions', 'Permissions'),
    ('<skills_instructions>', 'Skills'),
    ('<model_instructions>', 'Model instructions'),
    ('## Memory', 'Memory'),
    ('<multi_agent_', 'Collaboration'),
    ('<app-context>', 'App context'),
)


def _size(value):
    try:
        return ntok(value)
    except (ValueError, RecursionError, OverflowError):
        return 0


def _texts(content):
    """Ignore images, encrypted items and internal metadata."""
    if isinstance(content, str):
        yield content
    elif isinstance(content, list):
        for part in content:
            if isinstance(part, str):
                yield part
            elif isinstance(part, dict) and isinstance(part.get('text'), str):
                yield part['text']


def _message(role, text):
    start = text.lstrip()
    if role in ('developer', 'system') and start.startswith('<tools>'):
        # Desktop may advertise deferred MCP namespaces in a developer block.
        for line in text.splitlines(keepends=True):
            m = _MCP_LINE.match(line)
            yield (('mcp', m[1], 'schema') if m else ('tools', 'Tool catalog', 'schema')), _size(line)
        return
    if role in ('developer', 'system', 'user'):
        for prefix, label in _INSTRUCTIONS:
            if start.startswith(prefix):
                yield ('instructions', label, 'message'), _size(text)
                return
    if role in ('developer', 'system'):
        yield ('instructions', role.capitalize(), 'message'), _size(text)
    else:
        label = {'user': 'User', 'assistant': 'Assistant'}.get(role, 'Other messages')
        yield ('conversation', label, 'message'), _size(text)


def _allocate(spans, total, raw):
    """Scale cumulative boundaries to integers without rounding away any tokens."""
    if not raw or not total:
        return
    position = end = 0
    for key, weight in spans:
        position += weight
        new_end = (position * total + raw // 2) // raw
        if new_end != end:
            yield key, new_end - end
        end = new_end


def _row(key, uses=0):
    category, name, part = key
    result = dict(category=category, name=name, part=part, fresh=0, cached=0,
                  output=0, reasoning=0, invocations=uses)
    if category == 'mcp' and name.startswith('mcp__'):
        result['server'] = name[5:].split('__', 1)[0]
    return result


@dataclass
class _Wrapper:
    """Desktop emits child tool metadata between functions.exec and its result."""
    cid: str
    position: int
    observed: Counter = field(default_factory=Counter)
    seen: set = field(default_factory=set)
    parts: list | None = None

    def resolve(self, history):
        if not self.observed or self.parts is None:
            return _EXEC
        args = next(p for p in self.parts if p['name'] == _EXEC[1] and p['invocations'])
        args['invocations'] = 0
        for label, count in self.observed.items():
            child = _row((*label, 'arguments'), count)
            self.parts.append(child)
            if len(self.observed) == 1:
                # Move only this call's output. Previous calls can contribute input
                # to the same row. The next requests will reuse the new label.
                child['output'], args['output'] = args['output'], 0
                history[self.position] = ((*label, 'arguments'), history[self.position][1])
                if not (args['fresh'] or args['cached']):
                    self.parts.remove(args)
                return label
        # A combined script and its single result cannot be split reliably.
        return _EXEC


class Attribution:
    """Follow response items in rollout order, with a boundary per usage record."""

    def __init__(self, meta):
        base = meta.get('base_instructions') or meta.get('instructions')
        if isinstance(base, dict):
            base = base.get('text')
        self.base = _size(base) if isinstance(base, str) else 0
        self._reset()

    def _reset(self):
        self.history = []
        if self.base:
            self.history.append((('instructions', 'Base instructions', 'message'), self.base))
        self.tools = {}
        self.wrapper = None
        self.pending = []
        self.boundary = None
        self.invocations = Counter()

    def compact(self, data):
        self._reset()
        replacement = data.get('replacement_history')
        if isinstance(replacement, list):
            for item in replacement:
                if isinstance(item, dict):
                    self.item(item, replay=True)
        elif isinstance(data.get('message'), str):
            self.history.append((('conversation', 'Summary', 'message'), _size(data['message'])))

    def completed(self, item):
        if not self.wrapper or not isinstance(item, dict):
            return
        label = completed_tool(item)
        if not label:
            return
        uid = item.get('id')
        if isinstance(uid, str) and uid:
            if uid in self.wrapper.seen:
                return
            self.wrapper.seen.add(uid)
        self.wrapper.observed[label] += 1

    def item(self, item, *, replay=False):
        kind = item.get('type')
        if not isinstance(kind, str):
            return
        role = item.get('role')
        if not isinstance(role, str):
            role = ''
        cid = item.get('call_id')
        if not isinstance(cid, str):
            cid = ''
        spans = []
        generated = False
        if kind == 'additional_tools' and isinstance(item.get('tools'), list):
            for category, name, schema in tool_schemas(item['tools']):
                spans.append(((category, name, 'schema'), _size(schema)))
        elif kind in ('message', 'agent_message'):
            generated = role == 'assistant'
            for text in _texts(item.get('content')):
                spans.extend(_message(role, text))
        elif kind.endswith('_call_output'):
            label = self.tools.pop(cid, ('unattributed', 'Unmatched tool result'))
            if self.wrapper and self.wrapper.cid == cid:
                label = self.wrapper.resolve(self.history)
                self.wrapper = None
            size = sum(_size(s) for s in _texts(item.get('output')))
            spans.append(((*label, 'result'), size))
        elif kind.endswith('_call'):
            generated = True
            label = tool_label(item)
            if cid:
                self.tools[cid] = label
            key = (*label, 'arguments')
            args = item.get('arguments') or item.get('input') or item.get('action')
            spans.append((key, _size(args) + _size(label[1])))
            if not replay:
                self.invocations[key] += 1
                # Child events have no parent ID. Never bind concurrent wrappers.
                self.wrapper = None
                if label == _EXEC and cid and len(self.tools) == 1 and sum(self.invocations.values()) == 1:
                    self.wrapper = _Wrapper(cid, len(self.history))
        else:
            # Hidden reasoning is billed from usage. Ciphertext is not a token estimate.
            return
        if generated and not replay:
            if self.boundary is None:
                self.boundary = len(self.history)
            self.pending.extend(spans)
        self.history.extend(spans)

    def finish(self, values):
        """Use measured totals, estimate the cached prefix and split visible output."""
        inp, cached, output, reasoning, _ = values
        # The current answer only enters the input of subsequent requests.
        raw = sum(n for _, n in islice(self.history, self.boundary))
        known = min(raw, inp)
        rows = {}

        def row(key):
            if key not in rows:
                rows[key] = _row(key, self.invocations[key])
            return rows[key]

        def consume(key, n):
            nonlocal cached
            hit = min(cached, n)
            target = row(key)
            target['cached'] += hit
            target['fresh'] += n - hit
            cached -= hit

        # Missing context (e.g. encrypted compaction) precedes recent tool results.
        if inp > known:
            consume(_UNKNOWN, inp - known)
        for key, n in _allocate(islice(self.history, self.boundary), known, raw):
            consume(key, n)
        if reasoning:
            row(_REASON)['reasoning'] = row(_REASON)['output'] = reasoning
        visible = output - reasoning
        weight = sum(n for _, n in self.pending)
        if visible and not weight:
            row(('unattributed', 'Unobserved output', 'other'))['output'] = visible
        for key, n in _allocate(self.pending, visible, weight):
            row(key)['output'] += n
        for key in self.invocations:
            row(key)
        self.pending.clear()
        self.boundary = None
        self.invocations.clear()
        parts = list(rows.values())
        if self.wrapper and self.wrapper.parts is None:
            self.wrapper.parts = parts
        return parts
