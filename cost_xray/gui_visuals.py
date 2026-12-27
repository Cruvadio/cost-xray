"""Vector artwork and scalable, local-only charts for Cost Xray."""
from __future__ import annotations

import math
from functools import lru_cache

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QToolTip, QWidget

from cost_xray.dashboard import SOURCES, compact

TEAL = '#087F75'
INK = '#172D39'
MUTED = '#617583'
AGENTS = {'desktop': '#0D9788', 'codex': '#6963CF', 'claude': '#E99249'}
TOKEN_COLORS = ('#376FB3', '#0D9788', '#E99249', '#7965C5')
_PATHS = {
    'refresh': 'M20 5v6h-6 M4 19v-6h6 M20 11a8 8 0 0 0-15-3 M4 13a8 8 0 0 0 15 3',
    'export': 'M12 3v12 M7 10l5 5 5-5 M4 15v4q0 2 2 2h12q2 0 2-2v-4',
    'overview': 'M3 4h7v7H3z M14 4h7v4h-7z M3 15h7v5H3z M14 12h7v8h-7z',
    'sessions': 'M3 5h18v6H3z M3 15h18v5H3z M7 8h1 M7 17.5h1',
    'settings': 'M4 7h3m5 0h8M4 17h8m5 0h3 M7 7a2.5 2.5 0 1 0 5 0 2.5 2.5 0 1 0-5 0 M12 17a2.5 2.5 0 1 0 5 0 2.5 2.5 0 1 0-5 0',
    'folder': 'M3 6q0-2 2-2h5l2 3h7q2 0 2 2v9q0 2-2 2H5q-2 0-2-2z M3 10h18',
    'model': 'M12 2l9 5v10l-9 5-9-5V7z M3 7l9 5 9-5 M12 12v10',
    'source': 'M4 4h16v16H4z M8 9l3 3-3 3 M13 15h3',
    'search': 'M10 3a7 7 0 1 0 0 14 7 7 0 1 0 0-14 M15 15l6 6',
    'down': 'M6 9l6 6 6-6',
    'right': 'M9 6l6 6-6 6',
    'close': 'M6 6l12 12 M18 6L6 18',
    'info': 'M12 3a9 9 0 1 0 0 18 9 9 0 1 0 0-18 M12 11v5 M12 8v.1',
    'play': 'M6 3l14 9-14 9z',
    'stop': 'M5 5h14v14H5z',
}


@lru_cache(maxsize=64)
def icon(kind, color=MUTED):
    if kind == 'logo':
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40">'
               '<rect width="40" height="40" rx="11" fill="#103A42"/>'
               '<path d="M10 28V18M20 28V12M30 28V9" stroke="#52DBC0" stroke-width="4" '
               'stroke-linecap="round"/><path d="M7 11L33 24" stroke="white" '
               'stroke-width="3" stroke-linecap="round"/></svg>')
    else:
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
               f'<path d="{_PATHS[kind]}" fill="none" stroke="{color}" stroke-width="1.8" '
               'stroke-linecap="round" stroke-linejoin="round"/></svg>')
    result = QIcon()
    renderer = QSvgRenderer(svg.encode())
    for size in (16, 20, 24, 32, 40, 64, 128):
        pix = QPixmap(size, size)
        pix.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pix)
        renderer.render(painter)
        painter.end()
        result.addPixmap(pix)
    return result


class TokenMeter(QWidget):
    def __init__(self):
        super().__init__()
        self.values = ()
        self.setFixedHeight(12)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()), 5, 5)
        p.setClipPath(path)
        p.fillRect(self.rect(), QColor('#EBF0F3'))
        x = 0
        total = sum(self.values)
        for value, color in zip(self.values, TOKEN_COLORS, strict=False):
            if value and total:
                width = self.width() * value / total
                p.fillRect(QRectF(x, 0, width, self.height()), QColor(color))
                if x:
                    p.fillRect(QRectF(x, 0, min(2, width / 2), self.height()), Qt.GlobalColor.white)
                x += width
        p.end()


def _scale(maximum):
    if not maximum:
        return 1
    step = 10 ** math.floor(math.log10(maximum / 4))
    return next(m * step for m in (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10) if 4 * m * step >= maximum)


class SpendPlot(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(130)
        self.setMouseTracking(True)
        self.setAccessibleName('Динамика расходов по источникам')
        self.buckets = []
        self.by_tokens = False
        self.active = None
        self._left = self._unit = 0

    def load(self, buckets, by_tokens):
        self.buckets = buckets
        self.by_tokens = by_tokens
        self.active = None
        self.update()

    def leaveEvent(self, event):
        self.active = None
        QToolTip.hideText()
        self.update()

    def mouseMoveEvent(self, event):
        if not self._unit:
            return
        i = int((event.position().x() - self._left) // self._unit)
        if not 0 <= i < len(self.buckets):
            self.leaveEvent(event)
            return
        if self.active != i:
            self.active = i
            bucket = self.buckets[i]
            lines = [bucket.caption + '    ' + bucket.amount(self.by_tokens)]
            for key, name in SOURCES.items():
                if key in bucket.values or key in bucket.missing:
                    lines.append(name + '    ' + bucket.amount(self.by_tokens, key))
            QToolTip.showText(event.globalPosition().toPoint(), '\n'.join(lines), self)
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            self._draw(painter)
        finally:
            painter.end()

    def _draw(self, p):
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = QFont('Segoe UI')
        font.setPixelSize(12)
        p.setFont(font)
        p.setPen(QColor(MUTED))
        maximum = max((sum(b.values.values()) for b in self.buckets), default=0)
        if not maximum:
            self._unit = 0
            known = any(b.values for b in self.buckets)
            message = 'Нет данных за этот период'
            if not self.by_tokens:
                message = 'Нет расходов' if known else 'Нет расходов с известной ценой'
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                       message)
            return
        tick = _scale(maximum)

        def label(value):
            if not value:
                return '0'
            if self.by_tokens:
                return compact(value)
            if value >= 1000:
                return '$' + compact(value)
            return '$' + f'{value:.5f}'.rstrip('0').rstrip('.').replace('.', ',')

        ticks = [label(i * tick) for i in range(5)]
        left = max(p.fontMetrics().horizontalAdvance(t) for t in ticks) + 12
        top, bottom = 11, self.height() - 29
        column = (self.width() - left - 6) / len(self.buckets)
        self._left, self._unit = left, column
        width = min(45, column * 0.66)
        height = bottom - top
        guide = QPen(QColor('#DAE4E8'))
        guide.setDashPattern([3, 4])
        for i, text in enumerate(ticks):
            y = bottom - i * height / 4
            p.setPen(QColor(MUTED))
            p.drawText(QRectF(0, y - 10, left - 11, 20), Qt.AlignmentFlag.AlignVCenter
                       | Qt.AlignmentFlag.AlignRight, text)
            p.setPen(guide if i else QPen(QColor('#DBE4E8')))
            p.drawLine(left, round(y), self.width() - 4, round(y))
        skip = max(1, math.ceil((36 if len(self.buckets) == 24 else 60) / column))
        last = len(self.buckets) - 1
        for i, bucket in enumerate(self.buckets):
            x = left + (i + 0.5) * column
            if i == self.active:
                p.fillRect(QRectF(x - column / 2, top, column, height), QColor('#E7F5F1'))
            total = sum(bucket.values.values())
            if total:
                h = max(2, height * total / (4 * tick))
                radius = min(width * 0.22, 4, h / 2)
                outline = QPainterPath()
                outline.addRoundedRect(QRectF(x - width / 2, bottom - h, width, h + radius),
                                       radius, radius)
                p.save()
                p.setClipPath(outline)
                y = bottom
                for key, color in AGENTS.items():
                    component = h * bucket.values.get(key, 0) / total
                    if component:
                        p.fillRect(QRectF(x - width / 2, y - component, width, component), QColor(color))
                        y -= component
                p.restore()
            if i == last or (i % skip == 0 and last - i >= skip):
                right = min(max(x, 26), self.width() - 25)
                p.setPen(QColor(MUTED))
                p.drawText(QRectF(right - 31, bottom + 7, 62, 20),
                           Qt.AlignmentFlag.AlignCenter, bucket.label)

    def sizeHint(self):
        return QSize(600, 195)
