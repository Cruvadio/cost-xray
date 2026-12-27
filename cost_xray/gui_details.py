"""Session → turn → call inspection, using only the currently filtered calls."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QHeaderView,
    QSizePolicy,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
)

from cost_xray.dashboard import SOURCES, dollars, grouped, number, summarize
from cost_xray.gui_components import box, button, card, label, model_name, project_name

_CATEGORIES = {
    'instructions': 'Инструкции',
    'mcp': 'Серверы MCP',
    'tools': 'Инструменты',
    'conversation': 'Диалог',
    'unattributed': 'Без привязки',
}
_PARTS = {
    'result': 'Результаты', 'arguments': 'Аргументы', 'schema': 'Описание',
    'message': 'Сообщения', 'reasoning': 'Рассуждения', 'other': 'Прочее',
}
_NAMES = {
    'System': 'Системные', 'Developer': 'Разработчик', 'User': 'Пользователь',
    'Assistant': 'Ассистент', 'Reasoning': 'Рассуждения', 'Skills': 'Навыки',
    'Summary': 'Сводка', 'Other messages': 'Другие сообщения',
    'Unobserved context': 'Остальной контекст', 'Unobserved output': 'Прочий вывод',
    'Unmatched tool result': 'Результат без вызова', 'Base instructions': 'Базовые',
    'User instructions': 'Инструкции пользователя', 'Model instructions': 'Инструкции модели',
    'Memory': 'Память', 'Environment': 'Окружение', 'Permissions': 'Разрешения',
    'Collaboration': 'Совместная работа', 'App context': 'Контекст приложения',
}


def _tree(names, widths):
    tree = QTreeWidget()
    tree.setHeaderLabels(names)
    tree.setUniformRowHeights(True)
    tree.setIndentation(16)
    tree.header().setStretchLastSection(False)
    tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    for i, width in enumerate(widths, 1):
        tree.setColumnWidth(i, width)
        tree.headerItem().setTextAlignment(i, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    return tree


def _path(row):
    category, name, part = row['category'], row['name'], row['part']
    path = [_CATEGORIES[category]]
    if category == 'mcp' and name.startswith('mcp__'):
        server, _, method = name[5:].partition('__')
        path.append(server)
        if method:
            path.append(method)
    elif category in ('mcp', 'tools'):
        path.append(name)
    else:
        path.append(_NAMES.get(name, name))
    if category in ('tools', 'mcp') or part == 'schema':
        path.append(_PARTS.get(part, part))
    return path


def _append_rows(parent, rows):
    groups = defaultdict(list)
    for path, row in rows:
        if path:
            groups[path[0]].append((path[1:], row))

    def cost(entries):
        return sum(row['usd'] or 0 for _, row in entries)

    for name, entries in sorted(groups.items(), key=lambda pair: -cost(pair[1])):
        known = sum(row['usd'] is not None for _, row in entries)
        price = dollars(cost(entries)) if known else '—'
        if 0 < known < len(entries):
            price += '*'
        metrics = [number(sum(row[k] for _, row in entries)) for k in ('fresh', 'cached', 'write', 'output')]
        node = QTreeWidgetItem(parent, [name, *metrics, price])
        node.setToolTip(0, name)
        node.setSizeHint(0, QSize(0, 33))
        for i in range(1, 6):
            node.setTextAlignment(i, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)
        _append_rows(node, entries)


class SessionDialog(QDialog):
    requested = Signal(object)

    def __init__(self, parent, calls):
        super().__init__(parent)
        self.setWindowTitle('Детализация сеанса')
        self.resize(min(1180, parent.width()), min(740, parent.height()))
        layout = box(self, vertical=True, margin=20, gap=12)
        last = calls[-1]
        heading = box()
        title = label(project_name(last.project), 'heading')
        title.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        title.setMinimumWidth(1)
        title.setToolTip(last.project)
        heading.addWidget(title)
        heading.addWidget(label('  /  ' + SOURCES[last.source], 'muted'))
        heading.addStretch()
        close = button('Закрыть')
        close.clicked.connect(self.accept)
        heading.addWidget(close)
        layout.addLayout(heading)
        identifier = label(last.session, 'muted')
        identifier.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        identifier.setToolTip(last.project)
        identifier.setMinimumWidth(1)
        layout.addWidget(identifier)
        self.caption = label('', 'detail')
        self.caption.setMinimumWidth(1)
        layout.addWidget(self.caption)
        panel, body = card(10)
        splitter = QSplitter()
        body.addWidget(splitter)
        layout.addWidget(panel, 1)
        self.navigation = _tree(['Ходы и вызовы', 'Расходы'], [98])
        self.navigation.setMinimumWidth(226)
        self.breakdown = _tree(['Категория', 'Ввод', 'Кеш', 'Запись', 'Вывод', 'Расходы'],
                               [98, 102, 87, 94, 103])
        self.breakdown.setMinimumWidth(570)
        for tree in (self.navigation, self.breakdown):
            splitter.addWidget(tree)
        splitter.setChildrenCollapsible(False)
        splitter.setSizes([305, 800])
        self.note = label('', 'warning')
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        layout.addWidget(label('Учитываются выбранные фильтры. Доли категорий рассчитаны приблизительно.', 'muted'))

        def entry(parent, title, group, tip):
            node = QTreeWidgetItem(parent, [title, summarize(group).price])
            node.setToolTip(0, tip)
            node.setTextAlignment(1, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)
            node.setSizeHint(0, QSize(0, 35))
            node.calls = group
            return node

        root = entry(self.navigation, 'Все вызовы', calls, last.project)
        for i, (turn, group) in enumerate(grouped(calls, 'turn').items(), 1):
            node = entry(self.navigation, 'Сводка' if turn == 'Сводка' else f'Ход {i}', group, turn)
            if turn != 'Сводка':
                for call in group:
                    stamp = datetime.fromtimestamp(call.timestamp).strftime('%d.%m %H:%M') if call.timestamp else '—'
                    entry(node, f'№{call.index}  ·  {stamp}', [call], model_name(call.model))
        self.navigation.setCurrentItem(root)
        self.navigation.currentItemChanged.connect(self.choose)

    def choose(self, node):
        if not node:
            return
        summary = summarize(node.calls)
        models = {c.model for c in node.calls}
        title = model_name(next(iter(models))) if len(models) == 1 else 'Несколько моделей'
        self.caption.setText(f'{summary.price}     ·     {number(summary.total)} токенов     ·     '
                             f'Вызовов {number(summary.calls)}     ·     {title}')
        self.caption.setToolTip(self.caption.text())
        self.breakdown.setColumnHidden(3, not summary.write)
        self.breakdown.clear()
        self.note.setText('Расчёт детализации…')
        self.note.show()
        self.requested.emit(node.calls)

    def display(self, rows, warnings):
        self.note.setText(' '.join(warnings))
        self.note.setVisible(bool(warnings))
        _append_rows(self.breakdown, [(_path(row), row) for row in rows])
        self.breakdown.expandToDepth(0)
