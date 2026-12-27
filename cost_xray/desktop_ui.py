"""Live, read-only view of local Codex Desktop usage."""
from __future__ import annotations

from collections import defaultdict
from pathlib import PureWindowsPath

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.reactive import reactive
from textual.screen import Screen
from textual.widgets import Footer, Header, Static
from textual.worker import get_current_worker

from cost_xray.desktop import totals
from cost_xray.tui import _h
from cost_xray.tui_app import DrillTable, Node

_COLUMNS = [
    ('Project / chat (UTC)', 'left', 24), ('Calls', 'right', 5),
    ('Fresh', 'right', 6), ('Cached', 'right', 6),
    ('Out', 'right', 6), ('Reason', 'right', 6), ('~USD', 'right', 9),
]
_DETAIL_COLUMNS = [
    ('Category / name / part', 'left', 24), ('Uses', 'right', 5),
    *_COLUMNS[2:],
]


def _columns(usage):
    usd = usage['usd']
    if usd is None:
        price = '—'
    elif 0 < usd < 0.001:
        price = '<$0.001'
    else:
        price = f'${usd:.3f}'
    tokens = [_h(usage[k]) for k in ('fresh', 'cached', 'output', 'reasoning')]
    return [str(usage['count']), *tokens, price]


def _tree(sessions, expanded):
    def row(label, key, calls, children=None):
        return Node(label, _columns(totals(calls)), data={'key': key},
                    children=children, expanded=key in expanded,
                    bold=len(key) == 1)

    projects = defaultdict(list)
    for session in sessions:
        if session['calls']:
            projects[session['project']].append(session)

    roots = []
    for project, chats in projects.items():
        chat_rows = []
        project_calls = []
        for chat in chats:
            sid = chat['id']
            calls = chat['calls']
            project_calls.extend(calls)
            turns = defaultdict(list)
            for index, call in enumerate(calls, 1):
                turns[call['turn']].append((index, call))
            turn_rows = []
            for number, (turn, entries) in enumerate(turns.items(), 1):
                key = (project, sid, turn)
                leaves = [
                    row(f'#{i} {call["model"]}', (*key, i), [call])
                    for i, call in reversed(entries)
                ]
                stamp = entries[-1][1]['timestamp'][11:19]
                turn_rows.append(row(f'Turn {number} {stamp}', key,
                                     [c for _, c in entries], leaves))
            stamp = calls[-1]['timestamp'][5:16].replace('T', ' ')
            label = f'{stamp} {sid[-8:]}'
            turn_rows.reverse()
            chat_rows.append(row(label, (project, sid), calls, turn_rows))
        name = PureWindowsPath(project).name or project or '(no project)'
        roots.append(row(name, (project,), project_calls, chat_rows))
    return roots


def _expanded(nodes):
    for node in nodes:
        if node.expanded:
            yield node.data['key']
        if node.children:
            yield from _expanded(node.children)


def _selected(table):
    visible = table._visible()
    if table.cursor < len(visible):
        return visible[table.cursor][0]
    return None


class _LiveScreen(Screen):
    BINDINGS = [
        Binding('escape', 'back', 'back'),
        Binding('q', 'app.quit', 'quit'),
    ]

    def __init__(self, source):
        super().__init__()
        self.source = source
        self._previous = None

    def on_mount(self) -> None:
        self._table = self.query_one(DrillTable)
        self._table.focus()
        self._reader = self._load()
        self.set_interval(3.0, self._poll)

    def _poll(self) -> None:
        if self._reader.is_finished and self.app.screen is self:
            self._reader = self._load()

    @work(thread=True)
    def _load(self) -> None:
        app = self.app
        snapshot = self._snapshot()
        if not get_current_worker().is_cancelled:
            app.call_from_thread(self._sync, snapshot)

    def _snapshot(self):
        return self.source.snapshot()

    def _sync(self, snapshot) -> None:
        if not self.is_mounted or snapshot == self._previous:
            return
        self._previous = snapshot
        table = self._table
        selected = _selected(table)
        key = selected.data['key'] if selected else None
        roots, usage, notes = self._rows(snapshot, set(_expanded(table.roots)))
        table.set_roots(roots)
        table.cursor = next((i for i, (n, _) in enumerate(table._visible())
                             if n.data['key'] == key), 0)
        table.footer = ['Total', *_columns(usage)] if roots else None
        table.refresh()
        if usage['usd'] is None:
            notes.append('— means some prices are unknown.')
        notes.extend(snapshot['warnings'])
        self.query_one('#desktop-note', Static).update(Text(' '.join(notes)))

    def action_back(self) -> None:
        if len(self.app.screen_stack) > 2:
            self.app.pop_screen()
        else:
            self.app.exit()


class DesktopScreen(_LiveScreen):
    BINDINGS = [Binding('b', 'breakdown', 'breakdown')]

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield DrillTable('Codex Desktop', _COLUMNS, 'green', id='desktop')
        yield Static('Reading local usage…', id='desktop-note')
        yield Footer()

    def _rows(self, snapshot, expanded):
        sessions = snapshot['sessions']
        calls = [c for s in sessions for c in s['calls']]
        notes = []
        if calls:
            notes.append('Output includes reasoning. USD uses API rates.')
            if any(s['source'] == 'totals' for s in sessions):
                notes.append('Includes usage inferred from cumulative totals.')
        else:
            notes.append('No Codex Desktop usage yet. Checking every 3s.')
        return _tree(sessions, expanded), totals(calls), notes

    def action_breakdown(self) -> None:
        node = _selected(self._table)
        if node:
            self.app.push_screen(BreakdownScreen(self.source, node))

    def on_drill_table_picked(self, message: DrillTable.Picked) -> None:
        self.app.push_screen(BreakdownScreen(self.source, message.node))


def _detail_totals(parts):
    usage = totals(parts)
    usage['count'] = sum(p['invocations'] for p in parts)
    return usage


def _detail_groups(parts, path=()):
    fields = ('category', 'server', 'name', 'part') if path[:1] == ('mcp',) else (
        'category', 'name', 'part',
    )
    field = fields[len(path)]
    groups = defaultdict(list)
    for part in parts:
        groups[part.get(field) or 'unknown'].append(part)
    rows = []
    for label, group in groups.items():
        key = (*path, label)
        children = _detail_groups(group, key) if field != 'part' else []
        rows.append((key, _detail_totals(group), children))
    rows.sort(key=lambda row: (row[1]['usd'] is None, -(row[1]['usd'] or 0)))
    return rows


def _detail_tree(groups, expanded):
    return [
        Node(key[-1], _columns(usage), data={'key': key},
             children=_detail_tree(children, expanded) if children else None,
             expanded=key in expanded, bold=len(key) == 1)
        for key, usage, children in groups
    ]


class _BreakdownTable(DrillTable):
    cursor = reactive(0, init=False)

    def set_roots(self, roots):
        super().set_roots(roots)
        self.watch_cursor()

    def watch_cursor(self):
        if self.is_mounted:
            node = _selected(self)
            path = ' › '.join(node.data['key']) if node else ''
            self.screen.query_one('#selection', Static).update(Text(path))


class BreakdownScreen(_LiveScreen):
    def __init__(self, source, node):
        super().__init__(source)
        self._key = node.data['key']
        self._title = Text(f'Breakdown · {node.label}')
        self._details = None
        if len(self._key) == 1:
            self._threads = {chat.data['key'][1] for chat in node.children}
        else:
            self._threads = {self._key[1]}

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield _BreakdownTable(self._title, _DETAIL_COLUMNS, 'green')
        yield Static(id='selection')
        yield Static('Estimating local usage…', id='desktop-note')
        yield Footer()

    def _snapshot(self):
        if self._details is None:
            self._details = self.source.with_details(thread_ids=self._threads)
        snapshot = self._details.snapshot()
        parts = []
        for chat in snapshot['sessions']:
            if chat['id'] not in self._threads:
                continue
            for index, call in enumerate(chat['calls'], 1):
                if len(self._key) >= 3 and call['turn'] != self._key[2]:
                    continue
                if len(self._key) == 4 and index != self._key[3]:
                    continue
                parts.extend(call['breakdown'])
        return {'groups': _detail_groups(parts), 'usage': _detail_totals(parts),
                'warnings': snapshot['warnings']}

    def _rows(self, snapshot, expanded):
        roots = _detail_tree(snapshot['groups'], expanded)
        if roots:
            notes = [
                'Estimated attribution at API rates. Uses = new tool calls.',
                'Output includes reasoning.',
            ]
        else:
            notes = ['No breakdown available for this selection yet.']
        return roots, snapshot['usage'], notes
