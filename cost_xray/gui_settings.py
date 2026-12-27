"""Per-user dashboard preferences and independent Windows startup controls."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSettings, Signal
from PySide6.QtWidgets import QCheckBox, QWidget

from cost_xray import autostart
from cost_xray.gui_components import Combo, box, button, card, label


class Preferences(QWidget):
    worker_requested = Signal(str)
    exit_requested = Signal()
    interval_changed = Signal(int)
    refresh_requested = Signal()

    def __init__(self, has_tray):
        super().__init__()
        self.config = QSettings(str(Path.home() / '.cost-xray' / 'gui.ini'), QSettings.Format.IniFormat)
        layout = box(self, vertical=True, margin=26, gap=16)
        layout.addWidget(label('Настройки', 'heading'))
        columns = box(gap=16)
        layout.addLayout(columns)
        panel, body = card(gap=16)
        columns.addWidget(panel, 1)
        body.addWidget(label('Окно и системный трей', 'detail'))
        interval = box()
        interval.addWidget(label('Обновление данных'))
        interval.addStretch()
        self.period = Combo()
        for seconds, title in ((5, '5 секунд'), (15, '15 секунд'), (30, '30 секунд'),
                               (60, '1 минута'), (0, 'Вручную')):
            self.period.addItem(title, seconds)
        self.period.setFixedWidth(148)
        saved = self.config.value('seconds', '15')
        self.period.setCurrentIndex(next((i for i in range(self.period.count())
                                         if str(self.period.itemData(i)) == str(saved)), 1))
        self.period.currentIndexChanged.connect(self._set_period)
        interval.addWidget(self.period)
        body.addLayout(interval)
        self.hide_on_close = QCheckBox('При закрытии сворачивать в трей')
        self.hide_on_close.setChecked(self.config.value('hide', True, type=bool))
        self.hide_on_close.setEnabled(has_tray)
        self.hide_on_close.clicked.connect(lambda value: self.config.setValue('hide', value))
        body.addWidget(self.hide_on_close)
        self.gui_start = QCheckBox()
        self.gui_start.clicked.connect(lambda value: self._startup(autostart.set_gui_enabled, value))
        body.addWidget(self.gui_start)
        self.gui_hint = label('Откройте окно через значок в трее или повторным запуском.'
                              if has_tray else 'Трей недоступен. При запуске откроется окно.', 'muted')
        self.gui_hint.setWordWrap(True)
        body.addWidget(self.gui_hint)
        body.addStretch()

        panel, body = card(gap=16)
        columns.addWidget(panel, 1)
        body.addWidget(label('Фоновая обработка отчётов CLI', 'detail'))
        self.status = label()
        body.addWidget(self.status)
        actions = box()
        self.controls = {}
        for action, text, glyph in [('start', 'Запустить', 'play'), ('stop', 'Остановить', 'stop'),
                                    ('restart', 'Перезапустить', 'refresh')]:
            control = button(text, glyph)
            control.clicked.connect(lambda checked=False, a=action: self.worker_requested.emit(a))
            self.controls[action] = control
            actions.addWidget(control)
        actions.addStretch()
        body.addLayout(actions)
        self.worker_start = QCheckBox()
        self.worker_start.clicked.connect(lambda value: self._startup(autostart.set_enabled, value))
        body.addWidget(self.worker_start)
        hint = label('Обработчик обновляет отчёты для cx codex и cx claude. '
                     'Он продолжит работать после выхода из окна.', 'muted')
        hint.setWordWrap(True)
        body.addWidget(hint)
        body.addStretch()
        panel, body = card(gap=8)
        layout.addWidget(panel)
        body.addWidget(label('Откуда берутся данные', 'detail'))
        for line in ('Codex Desktop     ·     Локальные журналы из папки sessions в CODEX_HOME или ~/.codex.',
                     'Codex CLI и Claude Code     ·     Отчёты запусков через cx из ~/.cost-xray/sessions.',
                     'Суммы рассчитаны по ценам API. Списания и лимиты подписки здесь не отображаются.'):
            hint = label(line, 'muted')
            hint.setWordWrap(True)
            body.addWidget(hint)
        self.error = label('', 'warning')
        layout.addWidget(self.error)
        layout.addStretch()
        footer = box()
        footer.addStretch()
        quit_button = button('Выйти из Cost Xray', 'close')
        quit_button.clicked.connect(self.exit_requested)
        footer.addWidget(quit_button)
        layout.addLayout(footer)
        self.load({})

    def _set_period(self):
        value = self.period.currentData()
        self.config.setValue('seconds', value)
        self.interval_changed.emit(value)

    def _startup(self, setter, enabled):
        try:
            setter(enabled)
            self.error.clear()
        except (RuntimeError, OSError):
            self.error.setText('Не удалось изменить автозапуск. Проверьте права и путь установки.')
            checkbox = self.gui_start if setter is autostart.set_gui_enabled else self.worker_start
            checkbox.setChecked(not enabled)
        self.refresh_requested.emit()

    def load(self, state, pending=False):
        running = state.get('running')
        owned = bool(running and state.get('owned'))
        message = 'Проверка состояния…'
        if pending:
            message = 'Выполняется команда…'
        elif owned:
            message = f"Работает    ·    PID {state['pid']}    ·    Перезапусков {state.get('restarts', 0)}"
        elif running:
            message = 'Запущен из другой установки'
        elif running is False:
            message = 'Остановлен'
        self.status.setText(message)
        for action, control in self.controls.items():
            control.setEnabled(not pending and (running is False if action == 'start' else owned))
        for checkbox, key, title in (
            (self.gui_start, 'gui_autostart', 'Открывать в трее при входе в Windows'),
            (self.worker_start, 'autostart', 'Запускать при входе в Windows'),
        ):
            value = state.get(key)
            checkbox.setChecked(value == 'enabled')
            checkbox.setEnabled(value in ('enabled', 'disabled'))
            checkbox.setText(title + (' (другая установка)' if value == 'other' else ''))
