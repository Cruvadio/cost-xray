"""Live, read-only view of local Codex Desktop usage."""
from __future__ import annotations

from collections import defaultdict
from pathlib import PureWindowsPath

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.screen import Screen
from textual.widgets import Footer, Header, Static

from cost_xray.desktop import totals
from cost_xray.tui import _h
from cost_xray.tui_app import DrillTable, Node

_COLUMNS = [
    ('Project / chat (UTC)', 'left', 24), ('Calls', 'right', 5),
    ('Fresh', 'right', 6), ('Cached', 'right', 6),
    ('Out', 'right', 6), ('Reason', 'right', 6), ('~USD', 'right', 9),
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


class DesktopScreen(Screen):
    BINDINGS = [
        Binding('escape', 'back', 'back'),
        Binding('q', 'app.quit', 'quit'),
    ]

    def __init__(self, source):
        super().__init__()
        self.source = source
        self._previous = None

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield DrillTable('Codex Desktop', _COLUMNS, 'green', id='desktop')
        yield Static('Reading local usage…', id='desktop-note')
        yield Footer()

    def on_mount(self) -> None:
        self._table = self.query_one(DrillTable)
        self._table.focus()
        self._reader = self._load()
        self.set_interval(3.0, self._poll)

    def _poll(self) -> None:
        if self._reader.is_finished:
            self._reader = self._load()

    @work(thread=True)
    def _load(self) -> None:
        snapshot = self.source.snapshot()
        self.app.call_from_thread(self._sync, snapshot)

    def _sync(self, snapshot) -> None:
        if not self.is_mounted or snapshot == self._previous:
            return
        self._previous = snapshot
        table = self._table
        visible = table._visible()
        key = None
        if table.cursor < len(visible):
            key = visible[table.cursor][0].data['key']
        sessions = snapshot['sessions']
        table.set_roots(_tree(sessions, set(_expanded(table.roots))))
        table.cursor = next((i for i, (n, _) in enumerate(table._visible())
                             if n.data['key'] == key), 0)
        calls = [c for s in sessions for c in s['calls']]
        usage = totals(calls)
        table.footer = ['Total', *_columns(usage)] if calls else None
        table.refresh()

        notes = []
        if calls:
            notes.append('Output includes reasoning. USD uses API rates.')
            if usage['usd'] is None:
                notes.append('— means some prices are unknown.')
            if any(s['source'] == 'totals' for s in sessions):
                notes.append('Includes usage inferred from cumulative totals.')
        else:
            notes.append('No Codex Desktop usage yet. Checking every 3s.')
        notes.extend(snapshot['warnings'])
        self.query_one('#desktop-note', Static).update(Text(' '.join(notes)))

    def action_back(self) -> None:
        if len(self.app.screen_stack) > 2:
            self.app.pop_screen()
        else:
            self.app.exit()
