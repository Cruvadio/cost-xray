"""Native Windows dashboard. Loading reports never starts capture or the worker."""
from __future__ import annotations

import argparse
import sys
from datetime import datetime

import portalocker
from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal, Slot
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QMainWindow,
    QMessageBox,
    QScrollArea,
    QStackedWidget,
    QWidget,
)

from cost_xray import autostart, background
from cost_xray.dashboard import export_csv, in_period, summarize
from cost_xray.dashboard_data import DashboardSource
from cost_xray.gui_components import STYLE, Options, box, button, label
from cost_xray.gui_details import SessionDialog
from cost_xray.gui_reports import Reports
from cost_xray.gui_settings import Preferences
from cost_xray.gui_tray import SingleInstance, Tray
from cost_xray.gui_visuals import icon


class Jobs(QObject):
    finished = Signal(str, object, object)

    def __init__(self, parent):
        super().__init__(parent)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)

    def submit(self, tag, work):
        def run():
            try:
                result = work()
            except Exception as exc:
                # A parser exception can contain text from the underlying session.
                self.finished.emit(tag, None, type(exc).__name__)
            else:
                self.finished.emit(tag, result, None)

        self.pool.start(QRunnable.create(run))


def _status():
    try:
        return dict(background.status(), gui_autostart=autostart.gui_status())
    except (OSError, RuntimeError, portalocker.exceptions.LockException):
        return {}


class DashboardWindow(QMainWindow):
    def __init__(self, source=None):
        super().__init__()
        self.setWindowTitle('Cost Xray')
        self.setWindowIcon(icon('logo'))
        self.setMinimumSize(900, 500)
        area = self.screen().availableGeometry()
        self.resize(min(1250, area.width() - 24), min(830, area.height() - 58))
        self.source = source or DashboardSource()
        self.jobs = Jobs(self)
        self.jobs.finished.connect(self._receive, Qt.ConnectionType.QueuedConnection)
        self.loading = self.controlling = self.exiting = False
        self.dialog = None
        self.pending_detail = None
        self.detail_busy = False
        self.state = {}
        self.daily = '—'
        self.tray = Tray(self, self.windowIcon())
        self.tray.refresh_requested.connect(self.refresh)
        self.tray.worker_requested.connect(self.control)
        self.tray.quit_requested.connect(self.exit_app)
        canvas = QWidget()
        canvas.setObjectName('canvas')
        self.setCentralWidget(canvas)
        layout = box(canvas, vertical=True, gap=0)
        layout.addWidget(self._header())
        self.stack = QStackedWidget()
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.stack)
        layout.addWidget(scroll, 1)
        self.reports = Reports()
        self.reports.export_enabled.connect(self.export.setEnabled)
        self.reports.sessions_requested.connect(self.nav.group.button(1).click)
        self.reports.inspect_requested.connect(self.inspect_session)
        self.stack.addWidget(self.reports)
        self.settings = Preferences(self.tray.available)
        self.settings.worker_requested.connect(self.control)
        self.settings.exit_requested.connect(self.exit_app)
        self.settings.refresh_requested.connect(self.sync_state)
        self.settings.interval_changed.connect(self.set_interval)
        self.stack.addWidget(self.settings)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.set_interval(self.settings.period.currentData())
        QShortcut(QKeySequence('F5'), self, activated=self.refresh)
        QShortcut(QKeySequence('Ctrl+F'), self, activated=self.reports.search.setFocus)
        self.sync_state()
        self.refresh()

    def _header(self):
        bar = QFrame()
        bar.setObjectName('top')
        line = box(bar, margin=(26, 0, 26, 0), gap=10)
        logo = label()
        logo.setPixmap(icon('logo').pixmap(36, 36))
        line.addWidget(logo)
        line.addWidget(label('Cost Xray', 'brand'))
        line.addSpacing(25)
        self.nav = Options([('Обзор', 'overview'), ('Сеансы', 'sessions'),
                            ('Настройки', 'settings')], mode='tabs')
        self.nav.group.idClicked.connect(self.navigate)
        line.addWidget(self.nav)
        line.addStretch()
        self.updated = label('', 'muted')
        line.addWidget(self.updated)
        self.reload = button('', 'refresh')
        self.reload.setFixedWidth(37)
        self.reload.setToolTip('Обновить отчёты (F5)')
        self.reload.setAccessibleName('Обновить')
        self.reload.clicked.connect(self.refresh)
        line.addWidget(self.reload)
        self.export = button('Экспорт CSV', 'export', 'primary')
        self.export.setToolTip('Сохранить отфильтрованные вызовы в CSV')
        self.export.setEnabled(False)
        self.export.clicked.connect(self.save)
        line.addWidget(self.export)
        return bar

    def navigate(self, page):
        self.stack.setCurrentIndex(int(page == 2))
        self.export.setVisible(page != 2)
        if page == 2:
            self.sync_state()
        else:
            self.reports.set_sessions(page == 1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.updated.setVisible(self.width() >= 970)

    def set_interval(self, seconds):
        self.timer.stop()
        if seconds:
            self.timer.start(seconds * 1000)

    def refresh(self):
        if not self.loading and not self.exiting:
            self.loading = True
            self.reload.setEnabled(False)
            self.updated.setText('Обновление…')
            self.jobs.submit('refresh', self.source.snapshot)

    def sync_state(self):
        self.state = _status()
        self.settings.load(self.state, self.controlling)
        self.tray.update_state({} if self.controlling else self.state, self.daily)

    def control(self, action):
        if self.controlling or self.exiting:
            return
        self.controlling = True
        self.sync_state()
        self.jobs.submit('worker', lambda: background.control(action))

    def inspect_session(self, calls):
        if self.dialog is not None:
            self.dialog.raise_()
            return
        self.dialog = SessionDialog(self, calls)
        self.dialog.requested.connect(self._request_detail)
        self.dialog.finished.connect(self._close_detail)
        self.dialog.open()
        self.dialog.choose(self.dialog.navigation.currentItem())

    def _close_detail(self):
        self.dialog.deleteLater()
        self.dialog = self.pending_detail = None

    def _request_detail(self, calls):
        # Coalesce repeated keyboard selections while a long transcript is read.
        if self.detail_busy:
            self.pending_detail = calls
            return
        self.detail_busy = True
        self.jobs.submit('detail', lambda: self.source.details(calls))

    @Slot(str, object, object)
    def _receive(self, tag, result, error):
        if self.exiting:
            return
        if tag == 'detail':
            self.detail_busy = False
            if self.pending_detail:
                calls, self.pending_detail = self.pending_detail, None
                self._request_detail(calls)
            elif self.dialog:
                if error:
                    self.dialog.display([], [f'Не удалось получить детализацию ({error}).'])
                else:
                    self.dialog.display(*result)
            return
        if tag == 'worker':
            self.controlling = False
            if error:
                QMessageBox.warning(self, 'Cost Xray', f'Команда обработчика не выполнена ({error}).')
            self.sync_state()
            self.refresh()
            return
        self.loading = False
        self.reload.setEnabled(True)
        if error:
            self.updated.setText('Ошибка обновления')
            self.updated.setToolTip(f'Не удалось прочитать отчёты ({error}). Нажмите F5 для повтора.')
            if not self.reports.loaded:
                self.reports.table.placeholder.setText('Не удалось загрузить отчёты. Нажмите F5 для повтора.')
        else:
            calls, issues = result
            now = datetime.now()
            self.updated.setText('Обновлено ' + now.strftime('%H:%M:%S'))
            self.updated.setToolTip('')
            self.reports.load(calls, issues, now.date())
            self.daily = summarize(in_period(calls, now.date(), 1)).price
        self.sync_state()

    def save(self):
        selection = self.reports.selection
        filename, _ = QFileDialog.getSaveFileName(
            self, 'Экспорт расходов', f'cost-xray-{self.reports.today}.csv', 'CSV (*.csv)')
        if filename:
            try:
                export_csv(filename, selection)
            except OSError:
                QMessageBox.warning(self, 'Cost Xray', 'Не удалось сохранить CSV. Проверьте путь и права.')

    def closeEvent(self, event):
        if not self.exiting and self.tray.available and self.settings.hide_on_close.isChecked():
            event.ignore()
            self.hide()
        else:
            event.accept()
            self.exit_app()

    def exit_app(self):
        if not self.exiting:
            self.exiting = True
            self.timer.stop()
            self.tray.dispose()
            self.hide()
            QApplication.quit()


def configure(app):
    app.setApplicationName('Cost Xray')
    app.setQuitOnLastWindowClosed(False)
    app.setStyle('Fusion')
    app.styleHints().setColorScheme(Qt.ColorScheme.Light)
    app.setStyleSheet(STYLE)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='cx gui')
    parser.add_argument('--tray', action='store_true', help='start in the Windows system tray')
    args = parser.parse_args(argv)
    app = QApplication([sys.argv[0]])
    configure(app)
    guard = SingleInstance()
    try:
        if not guard.acquire():
            return 0
    except (RuntimeError, OSError):
        QMessageBox.warning(None, 'Cost Xray', 'Не удалось открыть окно или подключиться к нему.')
        return 1
    window = None
    try:
        window = DashboardWindow()
        guard.show_requested.connect(window.tray.show_window)
        if not args.tray or not window.tray.available:
            window.show()
        return app.exec()
    finally:
        if window is not None:
            window.tray.dispose()
            window.jobs.pool.waitForDone()
        guard.close()


if __name__ == '__main__':
    raise SystemExit(main())
