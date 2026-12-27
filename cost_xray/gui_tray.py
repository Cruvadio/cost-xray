"""System tray controls and local window activation for Cost Xray."""
from __future__ import annotations

import hashlib
import os
import sys
import time
from functools import partial
from pathlib import Path

import portalocker
from PySide6.QtCore import QDir, QEventLoop, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QIcon
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QMainWindow, QMenu, QSystemTrayIcon

from cost_xray import runtime


class Tray(QObject):
    refresh_requested = Signal()
    worker_requested = Signal(str)
    quit_requested = Signal()

    def __init__(self, window: QMainWindow, icon: QIcon):
        super().__init__(window)
        self._window = window
        self.available = QSystemTrayIcon.isSystemTrayAvailable()
        if not self.available:
            return
        self._icon = QSystemTrayIcon(icon, self)
        self._menu = menu = QMenu(window)
        self._today = menu.addAction('')
        self._status = menu.addAction('')
        self._today.setEnabled(False)
        self._status.setEnabled(False)
        menu.addSeparator()
        menu.addAction('Открыть окно').triggered.connect(self.show_window)
        hide = menu.addAction('Скрыть окно')
        hide.triggered.connect(window.hide)
        menu.aboutToShow.connect(lambda: hide.setEnabled(window.isVisible()))
        menu.addAction('Обновить').triggered.connect(self.refresh_requested)
        menu.addSeparator()
        self._controls = {}
        for action, label in [
            ('start', 'Запустить обработчик'),
            ('stop', 'Остановить обработчик'),
            ('restart', 'Перезапустить обработчик'),
        ]:
            item = menu.addAction(label)
            item.triggered.connect(partial(self.worker_requested.emit, action))
            self._controls[action] = item
        menu.addSeparator()
        menu.addAction('Выход').triggered.connect(self.quit_requested)
        self._icon.setContextMenu(menu)
        self._icon.activated.connect(self._activated)
        self.update_state({}, '—')
        self._icon.show()

    def update_state(self, state: dict, today_text: str) -> None:
        if not self.available:
            return
        running = state.get('running')
        owned = bool(running and state.get('owned'))
        if owned:
            label = 'Обработчик запущен'
        elif running:
            label = 'Обработчик другой установки'
        elif running is False:
            label = 'Обработчик остановлен'
        else:
            label = 'Статус обработчика неизвестен'
        self._today.setText(f'Сегодня  {today_text}')
        self._status.setText(label)
        self._icon.setToolTip(f'Cost Xray\nСегодня  {today_text}\n{label}')
        self._controls['start'].setEnabled(running is False)
        self._controls['stop'].setEnabled(owned)
        self._controls['restart'].setEnabled(owned)

    def _activated(self, reason):
        activation = QSystemTrayIcon.ActivationReason
        if reason in (activation.Trigger, activation.DoubleClick):
            self.show_window()

    def show_window(self) -> None:
        window = self._window
        if window.isMinimized():
            window.setWindowState(
                window.windowState() & ~Qt.WindowState.WindowMinimized
            )
        window.show()
        window.raise_()
        window.activateWindow()

    def dispose(self) -> None:
        if self.available:
            self.available = False
            self._icon.hide()
            self._icon.setContextMenu(None)
            self._menu.close()


def _notify(name):
    client = QLocalSocket()
    client.connectToServer(name)
    if not client.waitForConnected(100):
        return False
    loop = QEventLoop()
    client.bytesWritten.connect(loop.quit)
    if client.write(b'show') != 4:
        raise RuntimeError('Не удалось передать запрос показа окна.')
    if client.bytesToWrite():
        QTimer.singleShot(2000, loop, loop.quit)
        loop.exec()
    if client.bytesToWrite():
        raise RuntimeError('Окно Cost Xray не отвечает.')
    client.disconnectFromServer()
    return True


def _instance_scope() -> tuple[Path, str]:
    root = Path.home() / '.cost-xray'
    profile = os.path.normcase(os.path.abspath(root))
    scope = profile + '\0' + runtime.installation_id(sys.prefix)
    return root, hashlib.sha256(os.fsencode(scope)).hexdigest()[:24]


def window_running() -> bool:
    """Check only this installation's lock, without creating files or raising the GUI."""
    root, suffix = _instance_scope()
    try:
        with portalocker.Lock(root / f'gui-{suffix}.lock', mode='r+b', timeout=0):
            return False
    except FileNotFoundError:
        return False
    except portalocker.exceptions.AlreadyLocked:
        return True


class SingleInstance(QObject):
    """A file lock selects one owner even when Windows shares the pipe."""

    show_requested = Signal()

    def __init__(self):
        super().__init__()
        self._root, suffix = _instance_scope()
        self._name = f'cost-xray-{suffix}'
        self._lock = portalocker.Lock(self._root / f'gui-{suffix}.lock',
                                      mode='a+b', timeout=0)
        self._server = QLocalServer(self)
        option = QLocalServer.SocketOption.UserAccessOption
        self._server.setSocketOptions(option)
        self._server.newConnection.connect(self._accept)

    def acquire(self) -> bool:
        if self._server.isListening():
            return True
        self._root.mkdir(exist_ok=True)
        # A concurrent launch can hold the lock before its pipe is listening.
        for _ in range(20):
            try:
                self._lock.acquire()
                break
            except portalocker.exceptions.AlreadyLocked:
                if _notify(self._name):
                    return False
                time.sleep(0.05)
            except portalocker.exceptions.LockException as exc:
                raise RuntimeError('Ошибка блокировки окна Cost Xray.') from exc
        else:
            raise RuntimeError('Другое окно Cost Xray не отвечает.')

        try:
            if os.name != 'nt':
                # Windows removes named pipes on exit. Unix leaves a socket
                # after a crash. Only its owner may reclaim it under the lock.
                path = Path(QDir.tempPath()) / self._name
                if path.is_symlink() or path.exists():
                    if (path.is_symlink() or not path.is_socket()
                            or path.stat().st_uid != os.getuid()):
                        raise RuntimeError('Путь локального канала занят.')
                    if _notify(self._name):
                        return False
                    QLocalServer.removeServer(self._name)
            if not self._server.listen(self._name):
                raise RuntimeError(self._server.errorString())
            return True
        finally:
            if not self._server.isListening():
                self._lock.release()

    def _accept(self):
        while self._server.hasPendingConnections():
            peer = self._server.nextPendingConnection()
            peer.setReadBufferSize(5)
            peer.disconnected.connect(self._receive)
            # Bound the lifetime of a peer that never finishes its message.
            QTimer.singleShot(1500, peer, peer.deleteLater)

    def _receive(self):
        peer = self.sender()
        if self._server.isListening() and bytes(peer.read(5)) == b'show':
            self.show_requested.emit()
        peer.deleteLater()

    def close(self) -> None:
        self._server.close()
        self._lock.release()
