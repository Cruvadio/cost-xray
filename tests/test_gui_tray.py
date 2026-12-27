from __future__ import annotations

import subprocess
import sys
from types import SimpleNamespace

import pytest

pytest.importorskip('PySide6')


@pytest.fixture
def app(tmp_path, monkeypatch):
    profile = tmp_path / 'Профиль Xray'
    profile.mkdir()
    for key in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA'):
        monkeypatch.setenv(key, str(profile))
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')

    from PySide6.QtWidgets import QApplication

    application = QApplication.instance() or QApplication([])
    assert application.platformName() == 'offscreen'
    return application


@pytest.fixture
def tray_icon(app, monkeypatch):
    from PySide6.QtCore import QObject, Signal
    from PySide6.QtWidgets import QSystemTrayIcon

    from cost_xray import gui_tray

    class MockTray(QObject):
        ActivationReason = QSystemTrayIcon.ActivationReason
        activated = Signal(object)
        available = True
        visible = False

        def __init__(self, _icon, parent):
            super().__init__(parent)

        @classmethod
        def isSystemTrayAvailable(cls):
            return cls.available

        def setContextMenu(self, menu):
            self.menu = menu

        def setToolTip(self, text):
            self.tooltip = text

        def show(self):
            self.visible = True

        def hide(self):
            self.visible = False

    monkeypatch.setattr(gui_tray, 'QSystemTrayIcon', MockTray)
    return MockTray


def test_tray_actions_and_ownership(tray_icon):
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QMainWindow

    from cost_xray.gui_tray import Tray

    window = QMainWindow()
    tray = Tray(window, QIcon())
    icon = tray._icon
    assert tray.available and icon.visible
    actions = {a.text(): a for a in icon.menu.actions()}
    start = actions['Запустить обработчик']
    stop = actions['Остановить обработчик']
    restart = actions['Перезапустить обработчик']
    requests = []
    tray.worker_requested.connect(requests.append)
    tray.refresh_requested.connect(lambda: requests.append('refresh'))
    tray.quit_requested.connect(lambda: requests.append('quit'))
    assert not any(a.isEnabled() for a in [start, stop, restart])
    tray.update_state(dict(running=False, owned=False), '$2.42')
    assert '$2.42' in icon.tooltip and 'остановлен' in icon.tooltip
    assert start.isEnabled() and not stop.isEnabled()
    start.trigger()
    tray.update_state(dict(running=True, owned=True), '$3.42')
    assert 'запущен' in icon.tooltip
    assert '$3.42' in icon.menu.actions()[0].text()
    assert not start.isEnabled() and stop.isEnabled() and restart.isEnabled()
    restart.trigger()
    stop.trigger()
    tray.update_state(dict(running=True, owned=False), '—')
    assert not any(a.isEnabled() for a in [start, stop, restart])
    assert 'другой установки' in icon.tooltip
    actions['Обновить'].trigger()
    actions['Выход'].trigger()
    assert requests == ['start', 'restart', 'stop', 'refresh', 'quit']
    tray.dispose()
    tray.dispose()
    assert not icon.visible and icon.menu is None


def test_activation_restores_minimized_window(tray_icon):
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QMainWindow

    from cost_xray.gui_tray import Tray

    window = QMainWindow()
    tray = Tray(window, QIcon())
    icon = tray._icon
    actions = {a.text(): a for a in icon.menu.actions()}
    actions['Открыть окно'].trigger()
    assert window.isVisible()
    actions['Скрыть окно'].trigger()
    assert not window.isVisible()
    icon.activated.emit(tray_icon.ActivationReason.Context)
    assert not window.isVisible()
    icon.activated.emit(tray_icon.ActivationReason.Trigger)
    assert window.isVisible()
    window.showMinimized()
    assert window.isMinimized()
    icon.activated.emit(tray_icon.ActivationReason.DoubleClick)
    assert window.isVisible() and not window.isMinimized()
    tray.dispose()
    window.close()


def test_unavailable_tray_still_allows_activation(tray_icon):
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QMainWindow

    from cost_xray.gui_tray import Tray

    tray_icon.available = False
    window = QMainWindow()
    tray = Tray(window, QIcon())
    assert not tray.available
    tray.update_state({}, '—')
    tray.show_window()
    assert window.isVisible()
    tray.dispose()
    window.close()


def test_second_launch_activates_first_and_lock_can_be_reused(app):
    from PySide6.QtNetwork import QLocalServer
    from PySide6.QtTest import QTest

    from cost_xray.gui_tray import SingleInstance

    first, second = SingleInstance(), SingleInstance()
    shown = []
    first.show_requested.connect(lambda: shown.append(True))
    try:
        assert first.acquire()
        assert first.acquire()
        option = QLocalServer.SocketOption.UserAccessOption
        assert first._server.socketOptions() == option
        assert not second.acquire()
        second.close()
        QTest.qWait(50)
        assert shown == [True]
        assert first._server.isListening()
        first.close()
        assert second.acquire()
    finally:
        second.close()
        first.close()


def test_guard_rejects_non_show_messages(app):
    from PySide6.QtNetwork import QLocalSocket
    from PySide6.QtTest import QTest

    from cost_xray.gui_tray import SingleInstance

    first = SingleInstance()
    shown = []
    first.show_requested.connect(lambda: shown.append(True))
    try:
        assert first.acquire()
        for data in [b'stop', b'show\n', b'showshow', b'SHOW', b'sho']:
            peer = QLocalSocket()
            peer.connectToServer(first._name)
            assert peer.waitForConnected(500)
            peer.write(data)
            QTest.qWait(20)
            peer.disconnectFromServer()
            QTest.qWait(20)
        assert not shown
    finally:
        first.close()


def test_guard_recovers_after_unclean_exit(app):
    from cost_xray.gui_tray import SingleInstance

    script = """
import os
from PySide6.QtCore import QCoreApplication
from cost_xray.gui_tray import SingleInstance
app = QCoreApplication([])
guard = SingleInstance()
if not guard.acquire():
    raise SystemExit(1)
os._exit(0)
"""
    subprocess.run([sys.executable, '-c', script], check=True, timeout=15,
                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    guard = SingleInstance()
    try:
        assert guard.acquire()
    finally:
        guard.close()


def test_scope_includes_profile_and_installation(app, tmp_path, monkeypatch):
    from cost_xray import gui_tray

    first = gui_tray.SingleInstance()
    other = tmp_path / 'other'
    other.mkdir()
    with monkeypatch.context() as local:
        local.setenv('HOME', str(other))
        local.setenv('USERPROFILE', str(other))
        second = gui_tray.SingleInstance()
    monkeypatch.setattr(gui_tray, 'sys', SimpleNamespace(prefix=str(other)))
    third = gui_tray.SingleInstance()
    try:
        assert first.acquire() and second.acquire() and third.acquire()
        assert len({g._name for g in (first, second, third)}) == 3
    finally:
        for guard in (first, second, third):
            guard.close()
