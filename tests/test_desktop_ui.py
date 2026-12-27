from __future__ import annotations

import asyncio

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
