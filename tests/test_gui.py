from __future__ import annotations

import csv
import time
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from cost_xray import cli
from cost_xray.dashboard_data import Call

pytest.importorskip('PySide6')


class Source:
    def __init__(self):
        now = datetime.now()
        call = Call('desktop', r'C:\Dev\Atlas', 'a', 'turn', 1, now.timestamp(),
                    'test', 20, 7, 0, 5, 2, 1.25)
        self.calls = [
            call, replace(call, index=2, usd=2.5), replace(
                call, source='codex', timestamp=(now - timedelta(days=1)).timestamp(),
                project=r'C:\Dev\Beta', model='other', usd=0.25),
        ]
        self.requests = []
        self.failure = False

    def snapshot(self):
        if self.failure:
            raise OSError('private content')
        return list(self.calls), []

    def details(self, calls):
        self.requests.append(calls)
        return [dict(category='mcp', name='mcp__test__search', part='result', fresh=0, cached=0,
                     write=0, output=0, usd=sum(c.usd for c in calls))], []


def _wait(win):
    from PySide6.QtWidgets import QApplication

    deadline = time.monotonic() + 6
    while win.loading or win.controlling or win.detail_busy:
        assert time.monotonic() < deadline
        QApplication.processEvents()
        time.sleep(0.005)
    QApplication.processEvents()


@pytest.fixture
def window(monkeypatch, tmp_path):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    monkeypatch.setenv('USERPROFILE', str(tmp_path))
    monkeypatch.setenv('HOME', str(tmp_path))
    from PySide6.QtWidgets import QApplication

    from cost_xray import gui

    app = QApplication.instance() or QApplication([])
    assert app.platformName() == 'offscreen'
    gui.configure(app)
    status = dict(running=False, owned=False, autostart='disabled', gui_autostart='disabled')
    monkeypatch.setattr(gui, '_status', lambda: status.copy())
    monkeypatch.setattr(gui.autostart, 'set_enabled', lambda _: pytest.fail('real autostart'))
    monkeypatch.setattr(gui.autostart, 'set_gui_enabled', lambda _: pytest.fail('real autostart'))
    monkeypatch.setattr(gui.background, 'control', lambda _: pytest.fail('real worker'))
    win = gui.DashboardWindow(Source())
    win.show()
    _wait(win)
    try:
        yield win
    finally:
        if win.dialog:
            win.dialog.reject()
        win.timer.stop()
        win.tray.dispose()
        win.jobs.pool.waitForDone()
        win.hide()
        win.deleteLater()
        app.processEvents()
        app.setStyleSheet('')


def test_shared_filters_period_metric_and_reset(window):
    view = window.reports
    assert view.overview.amount.text() == '$4,00'
    assert view.table.topLevelItemCount() == 2
    assert window.daily == '$3,75'
    assert not window.source.requests
    view.period.group.button(0).click()
    assert len(view.selection) == 2
    assert view.overview.comparison.text()
    assert view.overview.amount.text() == window.daily
    view.overview.measure.group.button(1).click()
    assert view.overview.amount.text() == '64'
    view.period.group.button(2).click()
    view.filters['source'].setCurrentIndex(view.filters['source'].findData('codex'))
    assert len(view.selection) == 1
    view.search.setText('ATLAS')
    assert not view.selection and not window.export.isEnabled()
    view.clear.click()
    assert len(view.selection) == 3 and window.export.isEnabled()
    view.dimensions.group.button(1).click()
    assert view.table.field == 'model'
    view.dimensions.group.button(2).click()
    assert view.table.field == 'source'
    window.resize(980, 655)
    assert not window.grab().isNull()


def test_navigate_with_mouse_analyze_one_session_and_switch_calls(window):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    view = window.reports
    table = view.table

    def select_first():
        item = table.topLevelItem(0)
        QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=table.visualItemRect(item).center())
        _wait(window)

    select_first()
    assert view.sessions and window.nav.index() == 1
    assert view.filters['project'].currentText() == 'Atlas'
    assert table.topLevelItemCount() == 1 and not window.source.requests
    select_first()
    dialog = window.dialog
    assert dialog.breakdown.topLevelItem(0).child(0).child(0).text(0) == 'search'
    assert dialog.breakdown.topLevelItem(0).text(5) == '$3,75'
    assert len(window.source.requests[0]) == 2
    turn = dialog.navigation.topLevelItem(1)
    dialog.navigation.setCurrentItem(turn.child(0))
    dialog.navigation.setCurrentItem(turn.child(1))
    _wait(window)
    assert dialog.breakdown.topLevelItem(0).text(5) == '$2,50'
    assert window.source.requests[-1] == [window.source.calls[1]]
    dialog.reject()
    assert window.dialog is None
    window.nav.group.button(0).click()
    assert len(view.selection) == 2
    view.clear.click()
    assert table.topLevelItemCount() == 2


def test_export_and_reload_preserve_filter_and_hide_errors(window, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QFileDialog

    path = tmp_path / 'счёт.csv'
    monkeypatch.setattr(QFileDialog, 'getSaveFileName', lambda *args: (str(path), 'CSV'))
    view = window.reports
    view.search.setText('beta')
    window.export.click()
    with path.open(encoding='utf-8-sig', newline='') as stream:
        _, call = csv.reader(stream, delimiter=';')
    assert call[1:3] == ['Codex CLI', r'C:\Dev\Beta']
    window.source.failure = True
    window.refresh()
    _wait(window)
    assert 'private' not in window.updated.toolTip()
    assert 'Ошибка' in window.updated.text() and len(view.selection) == 1
    window.source.failure = False
    window.source.calls.clear()
    window.refresh()
    _wait(window)
    assert view.search.text() == 'beta'
    assert not view.selection and not window.export.isEnabled()
    assert view.table.placeholder.isVisible()


def test_autostart_and_worker_are_independent_preferences(window, monkeypatch):
    from cost_xray import gui

    actions = []
    monkeypatch.setattr(gui.autostart, 'set_gui_enabled', lambda on: actions.append(('gui', on)))
    monkeypatch.setattr(gui.autostart, 'set_enabled', lambda on: actions.append(('worker', on)))
    monkeypatch.setattr(gui.background, 'control', lambda action: actions.append(action))
    window.nav.group.button(2).click()
    prefs = window.settings
    assert not actions and window.timer.isActive()
    prefs.period.setCurrentIndex(prefs.period.findData(0))
    assert not window.timer.isActive()
    prefs.gui_start.click()
    prefs.worker_start.click()
    prefs.controls['start'].click()
    _wait(window)
    assert actions == [('gui', True), ('worker', True), 'start']
    prefs.load(dict(running=True, owned=False, autostart='other', gui_autostart='disabled'))
    assert not prefs.worker_start.isEnabled() and prefs.gui_start.isEnabled()
    assert not any(b.isEnabled() for b in prefs.controls.values())


def test_close_to_tray_or_exit_when_unavailable(window, monkeypatch):
    monkeypatch.setattr(window.tray, 'available', True)
    assert not window.close() and not window.isVisible() and not window.exiting
    window.tray.show_window()
    assert window.isVisible()
    monkeypatch.setattr(window.tray, 'available', False)
    monkeypatch.setattr(window, 'exit_app', lambda: window.hide())
    assert window.close() and not window.isVisible()


def test_unknown_rates_dates_and_warning_recovery(window):
    source, view = window.source, window.reports
    source.calls = [replace(source.calls[0], timestamp=None, usd=None, project='')]
    window.refresh()
    _wait(window)
    assert not view.selection
    view.period.group.button(3).click()
    assert view.overview.amount.text() == '—' and window.export.isEnabled()
    assert 'без даты' in view.notice.toolTip()
    view.table.chosen.emit('')
    assert view.sessions and view.filters['project'].currentIndex() == 1
    assert len(view.selection) == 1


def test_startup_error_is_visible_and_rolls_back(window, monkeypatch):
    from cost_xray import autostart

    def denied(value):
        raise PermissionError

    monkeypatch.setattr(autostart, 'set_gui_enabled', denied)
    window.settings.gui_start.click()
    assert not window.settings.gui_start.isChecked()
    assert 'автозапуск' in window.settings.error.text()


def test_cli_routes_to_gui_without_consuming_tray_flag(monkeypatch):
    from cost_xray import gui

    monkeypatch.setattr(gui, 'main', lambda args: 42 if args == ['--tray'] else 1)
    assert cli.main(['gui', '--tray']) == 42
