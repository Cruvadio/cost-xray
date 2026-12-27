"""The overview and sessions share filters, period and export selection."""
from __future__ import annotations

from collections import Counter
from datetime import date, timedelta

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import QLineEdit, QSizePolicy, QWidget

from cost_xray.dashboard import SOURCES, in_period, number, series, summarize
from cost_xray.gui_components import (
    Combo,
    Options,
    Overview,
    ReportTable,
    box,
    button,
    card,
    label,
    model_name,
    project_name,
)
from cost_xray.gui_visuals import icon

_DAYS = (1, 7, 30, 0)
_DIMENSIONS = ('project', 'model', 'source')
_FILTERS = {
    'source': ('Все источники', 'source', SOURCES.get),
    'project': ('Все проекты', 'folder', project_name),
    'model': ('Все модели', 'model', model_name),
}


class Reports(QWidget):
    sessions_requested = Signal()
    inspect_requested = Signal(object)
    export_enabled = Signal(bool)

    def __init__(self):
        super().__init__()
        self.calls = []
        self.selection = []
        self.issues = []
        self.today = date.today()
        self.sessions = False
        self.loaded = False
        body = box(self, vertical=True, margin=(26, 19, 26, 12), gap=15)
        filters = box(gap=10)
        self.period = Options(['Сегодня', '7 дней', '30 дней', 'Всё время'], current=2)
        self.period.group.idClicked.connect(self.render)
        filters.addWidget(self.period)
        filters.addStretch()
        self.clear = button('', 'close')
        self.clear.setFixedWidth(36)
        self.clear.setToolTip('Сбросить фильтры и поиск')
        self.clear.clicked.connect(self.reset)
        filters.addWidget(self.clear)
        self.filters = {}
        for field, (title, glyph, _) in _FILTERS.items():
            combo = Combo()
            combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            combo.setMinimumWidth(166 if field == 'source' else 148)
            combo.setMaximumWidth(228)
            combo.setAccessibleName(title)
            combo.addItem(icon(glyph), title)
            combo.currentIndexChanged.connect(self.render)
            self.filters[field] = combo
            filters.addWidget(combo, 3)
        body.addLayout(filters)
        self.overview = Overview()
        self.overview.mode_changed.connect(self.render)
        self.overview.setMaximumHeight(420)
        body.addWidget(self.overview, 6)
        panel, table_layout = card((1, 0, 1, 9), 0)
        body.addWidget(panel, 5)
        line = box(margin=(10, 0, 16, 0), gap=14)
        self.dimensions = Options(['Проекты', 'Модели', 'Источники'], mode='tabs')
        self.dimensions.group.idClicked.connect(self.render)
        line.addWidget(self.dimensions)
        self.heading = label('  Сеансы', 'heading')
        self.heading.setMinimumHeight(57)
        line.addWidget(self.heading)
        line.addStretch()
        self.stats = label('', 'muted')
        line.addWidget(self.stats)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icon('search'), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setFixedWidth(224)
        self.search.setPlaceholderText('Поиск по отчётам')
        self.search.setToolTip('Путь проекта, модель, источник или ID сеанса')
        self.search.textChanged.connect(self.render)
        line.addWidget(self.search)
        table_layout.addLayout(line)
        self.table = ReportTable()
        self.table.setMinimumWidth(876)
        self.table.chosen.connect(self._choose)
        table_layout.addWidget(self.table, 1)
        bottom = box(gap=8)
        info = label()
        info.setPixmap(icon('info').pixmap(16, 16))
        bottom.addWidget(info)
        bottom.addWidget(label('Оценка по тарифам API. Суммы не отражают списания по подписке.', 'muted'))
        self.notice = label('', 'warning')
        self.notice.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.notice.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        bottom.addWidget(self.notice, 1)
        body.addLayout(bottom)
        self.set_sessions(False)

    def set_sessions(self, sessions):
        self.sessions = sessions
        self.overview.setVisible(not sessions)
        self.dimensions.setVisible(not sessions)
        self.heading.setVisible(sessions)
        self.render()

    def load(self, calls, issues, today):
        if self.loaded and self.calls == calls and self.issues == issues and self.today == today:
            return
        self.calls, self.issues, self.today = calls, issues, today
        self.loaded = True
        for field, combo in self.filters.items():
            title, glyph, display = _FILTERS[field]
            current = combo.currentData()
            values = {getattr(c, field) for c in calls}
            if current is not None:
                values.add(current)
            names = Counter(display(v) for v in values)
            with QSignalBlocker(combo):
                combo.clear()
                combo.addItem(icon(glyph), title)
                for value in sorted(values, key=lambda v: (display(v).casefold(), v)):
                    name = display(value)
                    combo.addItem(icon(glyph), value if names[name] > 1 else name, value)
                    combo.setItemData(combo.count() - 1, value or name, Qt.ItemDataRole.ToolTipRole)
                combo.setCurrentIndex(combo.findData(current) if current is not None else 0)
        self.render()

    def reset(self):
        for combo in self.filters.values():
            with QSignalBlocker(combo):
                combo.setCurrentIndex(0)
        with QSignalBlocker(self.search):
            self.search.clear()
        self.render()

    def _choose(self, key):
        if self.sessions:
            calls = [c for c in self.selection if (c.source, c.session) == key]
            if calls:
                self.inspect_requested.emit(calls)
        else:
            combo = self.filters[_DIMENSIONS[self.dimensions.index()]]
            with QSignalBlocker(combo):
                combo.setCurrentIndex(combo.findData(key))
            self.sessions_requested.emit()

    def render(self):
        days = _DAYS[self.period.index()]
        selection = self.calls
        filtered = False
        for name, combo in self.filters.items():
            value = combo.currentData()
            combo.setToolTip(value or combo.currentText())
            if value is not None:
                filtered = True
                selection = [c for c in selection if getattr(c, name) == value]
        query = self.search.text().strip().casefold().replace('\\', '/')
        if query:
            selection = [c for c in selection if any(query in value.casefold().replace('\\', '/')
                         for value in (c.project, c.model, c.session, SOURCES[c.source]))]
        self.clear.setVisible(filtered or bool(query))
        matching = selection
        selection = in_period(matching, self.today, days)
        self.selection = selection
        self.export_enabled.emit(bool(selection))
        summary = summarize(selection)
        info = f'Сеансов  {number(summary.sessions)}     ·     Вызовов  {number(summary.calls)}'
        self.stats.setText(info + ('     ·     ' + summary.price if self.sessions else ''))
        if not self.sessions:
            chart = series(selection, self.today, days, bool(self.overview.measure.index()))
            previous = summarize(in_period(matching, self.today - timedelta(days=days), days)) if days else None
            self.overview.load(summary, chart, previous, days)
        field = 'session' if self.sessions else _DIMENSIONS[self.dimensions.index()]
        empty = 'Нет совпадений. Измените период или фильтры.'
        if not self.loaded:
            empty = 'Загрузка локальных отчётов…'
        elif not self.calls:
            empty = 'Пока нет данных. Откройте сеанс Codex Desktop или запустите cx codex либо cx claude.'
        self.table.load(selection, field, empty)
        notes = []
        if summary.missing:
            notes.append('* В сумму входят только известные цены.' if summary.cost is not None
                         else 'Цена неизвестна. Доступны счётчики токенов.')
        if any(c.timestamp is None for c in self.calls):
            notes.append('Записи без даты видны только за всё время и не входят в график.')
        notes.extend(self.issues)
        self.notice.setToolTip('\n'.join(notes))
        self.notice.setText((notes[0] + (f'  (+{len(notes) - 1})' if len(notes) > 1 else '')) if notes else '')
