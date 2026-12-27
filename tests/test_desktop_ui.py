from __future__ import annotations

import asyncio
import threading

import pytest

pytest.importorskip('textual')


class Source:
    def __init__(self, sessions, warnings=()):
        self.sessions = sessions
        self.warnings = warnings

    def snapshot(self):
        return {'sessions': self.sessions, 'warnings': self.warnings}


def _call(turn, usd=0.25):
    return dict(turn=turn, timestamp='2026-03-04T16:01:02Z', model='test',
                fresh=50, cached=40, output=10, reasoning=8, usd=usd)


def _session(project, sid, calls):
    return dict(id=sid, project=project, source='records', calls=calls)


def test_desktop_shortcut_on_empty_home(monkeypatch, tmp_path):
    from cost_xray import tui
    from cost_xray.desktop_ui import DesktopScreen
    from cost_xray.tui_app import HomeScreen, XrayApp

    monkeypatch.setattr(tui, 'ROOT', tmp_path / 'empty')
    monkeypatch.setenv('CODEX_HOME', str(tmp_path))

    async def go():
        app = XrayApp()
        async with app.run_test() as pilot:
            await pilot.press('d')
            await app.workers.wait_for_complete()
            assert isinstance(app.screen, DesktopScreen)
            assert app.screen.source.root == tmp_path / 'sessions'
            await pilot.press('escape')
            assert isinstance(app.screen, HomeScreen)

    asyncio.run(go())


def test_desktop_refresh_keeps_selection_and_expansion():
    from cost_xray.tui_app import DrillTable, XrayApp

    calls = [_call('a'), _call('b'), _call('b')]
    session = _session(r'C:\work\repo', 'abcd1234', calls)
    source = Source([session])

    async def go():
        app = XrayApp(desktop=source)
        async with app.run_test() as pilot:
            await app.workers.wait_for_complete()
            table = app.screen.query_one(DrillTable)
            assert table.footer == [
                'Total', '3', '150', '120', '30', '24', '$0.750',
            ]
            await pilot.press('right', 'down', 'enter')
            await pilot.press('down', 'right', 'down')
            visible = [node for node, _ in table._visible()]
            assert [node.label for node in visible] == [
                'repo', '03-04 16:01 abcd1234', 'Turn 2 16:01:02',
                '#3 test', '#2 test', 'Turn 1 16:01:02',
            ]
            assert visible[2].cols == ['2', '100', '80', '20', '16', '$0.500']
            source.sessions = [
                _session('', 'new', [_call('z')]),
                dict(session, calls=calls + [_call('b')]),
            ]
            app.screen._poll()
            await app.workers.wait_for_complete()
            updated = [node for node, _ in table._visible()]
            assert updated[0].label == '(no project)'
            assert updated[table.cursor].label == '#3 test'
            assert updated[table.cursor - 1].label == '#4 test'
            assert table.footer[1] == '5'
            await pilot.press('q')
            assert app._exit

    asyncio.run(go())


def test_desktop_empty_state_and_partial_estimate():
    from textual.app import App
    from textual.screen import Screen
    from textual.widgets import Static

    from cost_xray.desktop_ui import DesktopScreen
    from cost_xray.tui_app import DrillTable

    source = Source([], ['Unreadable files: 1'])

    async def go():
        app = App()
        async with app.run_test() as pilot:
            previous = Screen()
            await app.push_screen(previous)
            await app.push_screen(DesktopScreen(source))
            await app.workers.wait_for_complete()
            table = app.screen.query_one(DrillTable)
            note = app.screen.query_one('#desktop-note', Static)
            assert 'No Codex Desktop usage' in str(note.render())
            assert 'Unreadable files: 1' in str(note.render())
            assert table.roots == []
            assert table.footer is None
            known = _session('demo', 'old', [_call('b')])
            unknown = _session('demo', 'new', [_call('a', None)])
            source.sessions = [dict(unknown, source='totals'), known]
            app.screen._poll()
            await app.workers.wait_for_complete()
            assert table.footer[-1] == '—'
            assert table.roots[0].cols[-1] == '—'
            prices = [n.cols[-1] for n in table.roots[0].children]
            assert prices == ['—', '$0.250']
            assert 'unknown' in str(note.render())
            assert 'cumulative totals' in str(note.render())
            await pilot.press('escape')
            assert app.screen is previous

    asyncio.run(go())


_TOOL = 'mcp__demo__long_tool_name_that_does_not_fit_the_table'


def _detailed_call(turn, amount):
    schema = dict(category='mcp', server='demo', name=_TOOL, part='schema', invocations=0,
                  fresh=10, cached=40, output=0, reasoning=0, usd=0.1)
    args = dict(category='mcp', server='demo', name=_TOOL, part='arguments', invocations=1,
                fresh=40, cached=0, output=10, reasoning=8, usd=amount - 0.1)
    return dict(_call(turn, amount), breakdown=[schema, args])


class DetailSource(Source):
    def __init__(self, sessions):
        super().__init__(sessions)
        self.requests = []
        self.details = Source(sessions)

    def with_details(self, *, thread_ids):
        assert threading.current_thread() is not threading.main_thread()
        self.requests.append(thread_ids)
        return self.details


@pytest.mark.parametrize(('level', 'shortcut', 'count', 'cost'), [
    (0, 'b', '4', '$15.000'),
    (1, 'b', '3', '$7.000'),
    (2, 'b', '2', '$6.000'),
    (3, 'b', '1', '$4.000'),
    (3, 'enter', '1', '$4.000'),
])
def test_breakdown_is_lazy_and_scoped(level, shortcut, count, cost):
    from cost_xray.desktop_ui import BreakdownScreen
    from cost_xray.tui_app import DrillTable, XrayApp

    source = DetailSource([
        _session('demo', 'one', [_detailed_call('a', 1),
                                 _detailed_call('b', 2),
                                 _detailed_call('b', 4)]),
        _session('demo', 'two', [_detailed_call('a', 8)]),
        _session('other', 'three', [_detailed_call('a', 16)]),
    ])

    async def go():
        app = XrayApp(desktop=source)
        async with app.run_test() as pilot:
            await app.workers.wait_for_complete()
            overview = app.screen
            for _ in range(level):
                await pilot.press('enter', 'down')
            assert not source.requests
            await pilot.press(shortcut)
            await app.workers.wait_for_complete()
            assert isinstance(app.screen, BreakdownScreen)
            expected = {'one', 'two'} if not level else {'one'}
            assert source.requests == [expected]
            table = app.screen.query_one(DrillTable)
            assert table.footer[1] == count
            assert table.footer[-1] == cost
            assert table.roots[0].cols == table.footer[1:]
            await pilot.press('escape')
            assert app.screen is overview
            assert overview.query_one(DrillTable).cursor == level

    asyncio.run(go())


def test_breakdown_refresh_keeps_full_name_and_selected_part():
    from textual.widgets import Static

    from cost_xray.tui_app import DrillTable, XrayApp

    call = _detailed_call('a', 1)
    source = DetailSource([_session('demo', 'one', [call])])

    async def go():
        app = XrayApp(desktop=source)
        async with app.run_test() as pilot:
            await app.workers.wait_for_complete()
            await pilot.press('b')
            await app.workers.wait_for_complete()
            table = app.screen.query_one(DrillTable)
            note = app.screen.query_one('#desktop-note', Static)
            selected = app.screen.query_one('#selection', Static)
            assert table.footer == [
                'Total', '1', '50', '40', '10', '8', '$1.000',
            ]
            await pilot.press('enter', 'down')
            assert 'mcp › demo' in str(selected.render())
            await pilot.press('enter', 'down')
            assert _TOOL in str(selected.render())
            await pilot.press('enter', 'down', 'down')
            assert 'schema' in str(selected.render())
            assert table._visible()[table.cursor][0].cols[0] == '0'

            schema, _ = call['breakdown']
            costlier = dict(schema, category='tools', name='read', usd=2)
            missing = dict(schema, name='unknown', usd=None)
            extra = dict(_call('b'), breakdown=[costlier, missing])
            source.details.sessions = [_session('demo', 'one', [call, extra])]
            source.details.warnings = ['Partial sessions: 1']
            app.screen._poll()
            await app.workers.wait_for_complete()
            assert source.requests == [{'one'}]
            assert table.footer[-1] == '—'
            assert table.roots[0].label == 'tools'
            assert table._visible()[table.cursor][0].label == 'schema'
            assert f'mcp › demo › {_TOOL} › schema' in str(selected.render())
            assert 'Partial sessions: 1' in str(note.render())
            assert 'unknown' in str(note.render())

            source.details.sessions = []
            app.screen._poll()
            await app.workers.wait_for_complete()
            assert table.footer is None
            assert 'No breakdown' in str(note.render())
            assert _TOOL not in str(selected.render())

    asyncio.run(go())
