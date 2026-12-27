"""Shared widgets, typography and report tables."""
from __future__ import annotations

from datetime import datetime
from pathlib import PureWindowsPath

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QStyledItemDelegate,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cost_xray.dashboard import SOURCES, compact, grouped, number, summarize
from cost_xray.gui_visuals import AGENTS, MUTED, TEAL, TOKEN_COLORS, SpendPlot, TokenMeter, icon

STYLE = """
QWidget { font-family: "Segoe UI"; font-size: 14px; color: #172D39; }
QMainWindow, QDialog, #canvas, QScrollArea, QScrollArea > QWidget > QWidget { background: #F2F6F7; }
QFrame#card { background: white; border: 1px solid #DCE5E9; border-radius: 13px; }
QFrame#top { background: white; border-bottom: 1px solid #DCE5E9; }
QLabel { background: transparent; }
QLabel#brand { font-size: 21px; font-weight: 700; }
QLabel#heading { font-size: 20px; font-weight: 650; }
QLabel#metric { font-size: 34px; font-weight: 650; }
QLabel#label { font-weight: 600; font-size: 15px; }
QLabel#muted { color: #617583; font-size: 13px; }
QLabel#warning { color: #925413; font-size: 13px; }
QLabel#detail { font-size: 16px; font-weight: 600; }
QLabel#ok { color: #087F75; font-weight: 600; }
QPushButton, QComboBox, QLineEdit {
    background: white; border: 1px solid #D7E1E5; border-radius: 7px;
    min-height: 34px; padding: 0 11px; font-weight: 500;
}
QPushButton:hover, QComboBox:hover { background: #F2FAF8; border-color: #9ABDBA; }
QPushButton:pressed { background: #DCEEEB; }
QPushButton:disabled, QComboBox:disabled { color: #96A7B0; background: #F5F7F9; }
QPushButton:focus, QComboBox:focus, QLineEdit:focus { border-color: #128A80; }
QPushButton#primary { background: #087F75; color: white; font-weight: 600; border: none; }
QPushButton#primary:hover { background: #066B63; }
QPushButton#primary:disabled { background: #96B9B7; }
QPushButton#tab { border: none; border-radius: 0; border-bottom: 3px solid transparent;
                  background: transparent; color: #5E717D; min-height: 48px; padding: 1px 14px 0; font-weight: 600; }
QFrame#top QPushButton#tab { min-height: 60px; }
QPushButton#tab:hover { color: #087F75; background: #F6FAFA; }
QPushButton#tab:checked { color: #087F75; border-color: #087F75; }
QFrame#segment { background: white; border: 1px solid #D7E1E5; border-radius: 8px; }
QFrame#mini { background: #EFF4F5; border-radius: 7px; }
QPushButton#option { border: none; min-height: 29px; font-size: 13px; font-weight: 600;
                     border-radius: 5px; background: transparent; color: #536978; padding: 0 11px; }
QPushButton#option:hover { background: #E5F4F1; }
QPushButton#option:checked { color: white; background: #087F75; }
QFrame#mini QPushButton#option:checked { background: white; color: #087F75; }
QComboBox { padding-left: 9px; padding-right: 19px; }
QComboBox::drop-down { border: none; width: 23px; }
QComboBox QAbstractItemView, QMenu { background: white; border: 1px solid #DFE8ED;
    selection-background-color: #DFF2EE; selection-color: #163033; outline: none; }
QMenu::item { padding: 7px 22px; }
QMenu::item:disabled { color: #697B86; }
QMenu::item:selected { background: #E6F3F1; }
QMenu::separator { height: 1px; background: #DFE8ED; }
QTreeWidget { border: none; background: white; outline: none; selection-background-color: #DFF2EE; }
QTreeWidget::item { border-bottom: 1px solid #EEF2F4; padding-left: 7px; padding-right: 7px; }
QTreeWidget::item:hover { background: #F3F9F9; }
QTreeWidget::item:selected { background: #DEF1EE; color: #133D42; }
QHeaderView::section { border: none; border-bottom: 1px solid #DFE8ED; background: #F6F9FA;
    color: #526977; font-size: 13px; font-weight: 600; padding: 7px 16px 7px 8px; }
QScrollBar:vertical { width: 10px; background: transparent; }
QScrollBar::handle:vertical { border-radius: 4px; background: #BFCDD4; min-height: 30px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QCheckBox { spacing: 9px; }
QToolTip { color: white; background: #17323D; padding: 7px; border: none; }
"""


def box(parent=None, *, vertical=False, margin=0, gap=8):
    layout = QVBoxLayout(parent) if vertical else QHBoxLayout(parent)
    layout.setContentsMargins(*((margin,) * 4 if isinstance(margin, int) else margin))
    layout.setSpacing(gap)
    return layout


def label(text='', role=''):
    item = QLabel(text)
    item.setTextFormat(Qt.TextFormat.PlainText)
    item.setObjectName(role)
    return item


def card(margin=22, gap=10):
    panel = QFrame()
    panel.setObjectName('card')
    return panel, box(panel, vertical=True, margin=margin, gap=gap)


def button(text='', glyph=None, role=''):
    b = QPushButton(text)
    b.setObjectName(role)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    if glyph:
        b.setIcon(icon(glyph, '#FFFFFF' if role == 'primary' else MUTED))
        b.setIconSize(QSize(17, 17))
    return b


class Options(QFrame):
    def __init__(self, names, current=0, *, mode='segment'):
        super().__init__()
        self.setObjectName(mode)
        self.group = QButtonGroup(self)
        tabs = mode == 'tabs'
        line = box(self, gap=3, margin=0 if tabs else 3)
        for i, name in enumerate(names):
            name, glyph = name if isinstance(name, tuple) else (name, None)
            b = button(name, glyph, 'tab' if tabs else 'option')
            b.setCheckable(True)
            if glyph:
                b.toggled.connect(lambda on, g=glyph, w=b: w.setIcon(icon(g, TEAL if on else MUTED)))
            self.group.addButton(b, i)
            b.setChecked(i == current)
            line.addWidget(b)

    def index(self):
        return self.group.checkedId()


class Combo(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        icon('down').paint(p, self.width() - 24, (self.height() - 16) // 2, 16, 16)
        p.end()


def dot(color):
    item = QLabel()
    item.setFixedSize(10, 10)
    item.setStyleSheet(f'background: {color}; border-radius: 4px;')
    return item


def project_name(path):
    return PureWindowsPath(path).name or path or 'Без проекта'


def model_name(model):
    return {'unknown': 'Неизвестная модель', 'mixed': 'Несколько моделей'}.get(model, model)


class Overview(QWidget):
    mode_changed = Signal()

    def __init__(self):
        super().__init__()
        layout = box(self, gap=16)
        main, body = card((22, 17, 22, 16), 5)
        layout.addWidget(main, 2)
        top = box()
        self.title = label('Расходы по тарифам API', 'label')
        self.title.setToolTip('Оценка в долларах США. Списания по подписке и остаток квоты здесь не отражены.')
        top.addWidget(self.title)
        top.addStretch()
        self.measure = Options(['USD', 'Токены'], mode='mini')
        self.measure.group.idClicked.connect(lambda _: self.mode_changed.emit())
        top.addWidget(self.measure)
        body.addLayout(top)
        amount = box(gap=16)
        self.amount = label('—', 'metric')
        amount.addWidget(self.amount)
        self.comparison = label('', 'muted')
        amount.addWidget(self.comparison)
        amount.addStretch()
        body.addLayout(amount)
        self.plot = SpendPlot()
        body.addWidget(self.plot, 1)
        legend = box(gap=7)
        for key, name in SOURCES.items():
            legend.addWidget(dot(AGENTS[key]))
            legend.addWidget(label(name, 'muted'))
            legend.addSpacing(12)
        legend.addStretch()
        body.addLayout(legend)

        other, side = card((22, 21, 22, 19), 10)
        other.setMinimumWidth(310)
        layout.addWidget(other, 1)
        self.counterpart = label('Всего токенов', 'label')
        self.counter = label('—', 'metric')
        side.addWidget(self.counterpart)
        side.addWidget(self.counter)
        self.meter = TokenMeter()
        side.addWidget(self.meter)
        side.addSpacing(3)
        self.counts = []
        for name, color in zip(('Новый ввод', 'Чтение кеша', 'Запись в кеш', 'Вывод'),
                               TOKEN_COLORS, strict=True):
            line = box(gap=9)
            line.addWidget(dot(color))
            line.addWidget(label(name))
            line.addStretch()
            value = label('', 'label')
            line.addWidget(value)
            self.counts.append(value)
            side.addLayout(line)
        self.reasoning = label('', 'muted')
        self.reasoning.setAlignment(Qt.AlignmentFlag.AlignRight)
        side.addWidget(self.reasoning)
        side.addStretch()
        self.cache = label('', 'ok')
        self.cache.setToolTip('Доля входных токенов, прочитанных из кеша.')
        side.addWidget(self.cache)

    def load(self, summary, buckets, previous, days):
        by_tokens = bool(self.measure.index())
        price, count = summary.price, compact(summary.total)
        self.amount.setText(count if by_tokens else price)
        self.amount.setToolTip(number(summary.total) if by_tokens else price)
        self.comparison.clear()
        if previous and previous.calls and summary.calls:
            base = previous.total if by_tokens else previous.cost
            valid = by_tokens or not (previous.missing or summary.missing)
            if base and valid:
                ratio = (summary.total if by_tokens else summary.cost) / base - 1
                period = 'вчера' if days == 1 else f'пред. {days} дней'
                self.comparison.setText(f'{ratio:+.1%}  ·  {period}'.replace('.', ',', 1))
                self.comparison.setToolTip('За предыдущий период  ' + (
                    number(base) if by_tokens else previous.price))
        self.counter.setText(price if by_tokens else count)
        self.counter.setToolTip(price if by_tokens else number(summary.total))
        titles = ['Расходы по тарифам API', 'Всего токенов']
        self.title.setText(titles[int(by_tokens)])
        self.counterpart.setText(titles[int(not by_tokens)])
        values = (summary.fresh, summary.cached, summary.write, summary.output)
        self.meter.values = values
        self.meter.update()
        for item, amount in zip(self.counts, values, strict=True):
            item.setText(number(amount))
        hit = f'{summary.cache_ratio:.1%}'.replace('.', ',') if summary.total > summary.output else '—'
        self.cache.setText(f'Из кеша получено  {hit}')
        self.reasoning.setText(f'Из них на рассуждения  {number(summary.reasoning)}')
        self.reasoning.setVisible(bool(summary.reasoning))
        self.plot.load(buckets, by_tokens)


class _Row(QTreeWidgetItem):
    def __lt__(self, other):
        i = self.treeWidget().sortColumn()
        return self.values[i] < other.values[i]


class _Share(QStyledItemDelegate):
    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        rect = option.rect.adjusted(9, 0, -58, 0)
        if rect.width() < 12:
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        for value, color in [(1, '#E7F0F0'), (index.data(Qt.ItemDataRole.UserRole) or 0, TEAL)]:
            painter.setBrush(QColor(color))
            painter.drawRoundedRect(QRectF(rect.x(), rect.center().y() - 3,
                                           rect.width() * value, 6), 3, 3)
        painter.restore()


_RIGHT = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight
_LEFT = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft


class ReportTable(QTreeWidget):
    chosen = Signal(object)

    def __init__(self):
        super().__init__()
        self.setRootIsDecorated(False)
        self.setUniformRowHeights(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self.setIconSize(QSize(16, 16))
        self._bar = _Share(self)
        self.itemClicked.connect(lambda row, _: self.chosen.emit(row.key))
        self.itemActivated.connect(lambda row, _: self.chosen.emit(row.key) if self.hasFocus() else None)
        self.field = ''
        self.placeholder = label('Данные загружаются…', 'muted')
        self.placeholder.setParent(self.viewport())
        self.placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.placeholder.setWordWrap(True)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.placeholder.setGeometry(self.viewport().rect())

    def load(self, rows, field, empty_message):
        session = field == 'session'
        same = self.field == field
        self.field = field
        selected = self.currentItem().key if same and self.currentItem() else None
        scroll = self.verticalScrollBar().value() if same else 0
        self.setUpdatesEnabled(False)
        self.setSortingEnabled(False)
        self.clear()
        if not same:
            self._header(field)
        groups = grouped(rows, field)
        total = sum(c.usd or 0 for c in rows)
        for key, calls in groups.items():
            summary = summarize(calls)
            if session:
                last = max(calls, key=lambda x: x.timestamp or 0)
                stamp = (datetime.fromtimestamp(last.timestamp).strftime('%d.%m.%y  %H:%M')
                         if last.timestamp else 'Без даты')
                title = project_name(last.project) + '   ·   ' + last.session[-8:]
                models = set(c.model for c in calls)
                model = model_name(last.model) if len(models) == 1 else 'Несколько моделей'
                tip = f'{last.project}\n{last.session}'
                texts = [title, SOURCES[last.source], model, stamp, number(summary.calls),
                         compact(summary.total), summary.price, '']
                sort = [title.casefold(), last.source, model, last.timestamp or 0, summary.calls,
                        summary.total, summary.cost if summary.cost is not None else -1, 0]
            else:
                share = (summary.cost or 0) / total if total else 0
                title = {'project': project_name, 'model': model_name,
                         'source': SOURCES.get}[field](key)
                tip = key if field == 'project' else title
                pct = f'{share:.0%}' if summary.cost is not None and total else '—'
                texts = [title, number(summary.sessions), number(summary.calls), compact(summary.total),
                         f'{summary.cache_ratio:.0%}', pct, summary.price, '']
                sort = [title.casefold(), summary.sessions, summary.calls, summary.total,
                        summary.cache_ratio, share, summary.cost if summary.cost is not None else -1, 0]
            row = _Row(texts)
            row.key, row.values = key, sort
            row.setSizeHint(0, QSize(0, 43))
            row.setIcon(0, icon({'model': 'model', 'source': 'source'}.get(field, 'folder'), TEAL))
            row.setIcon(7, icon('right', '#91A5AD'))
            row.setToolTip(0, tip or title)
            if not session:
                row.setData(5, Qt.ItemDataRole.UserRole, share)
            for i in range(7):
                row.setTextAlignment(i, _LEFT if i == 0 or session and i < 4 else _RIGHT)
            row.setToolTip(5 if session else 3, number(summary.total))
            strong = row.font(6)
            strong.setWeight(strong.Weight.DemiBold)
            row.setFont(6, strong)
            self.addTopLevelItem(row)
            if selected == key:
                self.setCurrentItem(row)
        self.setSortingEnabled(True)
        self.verticalScrollBar().setValue(scroll)
        self.placeholder.setText(empty_message)
        self.placeholder.setVisible(not groups)
        self.setUpdatesEnabled(True)

    def _header(self, field):
        session = field == 'session'
        title = {'project': 'Проект', 'model': 'Модель', 'source': 'Источник', 'session': 'Проект'}[field]
        headers = ([title, 'Источник', 'Модель', 'Активность', 'Вызовы', 'Токены'] if session
                   else [title, 'Сеансы', 'Вызовы', 'Токены', 'Кеш', 'Доля расходов'])
        self.setHeaderLabels([*headers, 'Расходы', ''])
        self.setItemDelegateForColumn(5, None if session else self._bar)
        head = self.header()
        head.setStretchLastSection(False)
        head.setMinimumSectionSize(34)
        head.setSectionsMovable(False)
        widths = [0, 139, 158, 150, 87, 118, 112, 34] if session else [0, 100, 105, 117, 86, 175, 118, 34]
        for i, width in enumerate(widths):
            self.headerItem().setTextAlignment(i, _LEFT if i == 0 or session and i < 4 else _RIGHT)
            if width:
                head.setSectionResizeMode(i, QHeaderView.ResizeMode.Interactive)
                self.setColumnWidth(i, width)
            else:
                head.setSectionResizeMode(i, QHeaderView.ResizeMode.Stretch)
        self.sortByColumn(3 if session else 6, Qt.SortOrder.DescendingOrder)
