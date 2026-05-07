"""CornerRing v4 — 4-arc health ring, respects corner_enabled."""
from __future__ import annotations
import math
from PyQt6.QtCore import Qt, QRectF
from PyQt6.QtWidgets import QWidget
from PyQt6.QtGui import QPainter, QColor, QPen, QFont
from style.theme import *
from pipeline.state_model import UIStateModel


class CornerRing(QWidget):
    def __init__(self, model: UIStateModel, parent=None):
        super().__init__(parent)
        self._model = model
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setStyleSheet("background:transparent;")
        self.setMinimumSize(80, 80)

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx, cy = self.width() / 2, self.height() / 2
        outer_r = min(cx, cy) - 4
        arc_w   = max(7, outer_r * 0.16)
        mid_r   = outer_r - arc_w / 2
        gap = 3.0
        for ci in range(4):
            start = ci * 90 + gap / 2 - 45
            span  = 90 - gap
            alert   = self._model.corner_alert(ci) is not None
            enabled = self._model.corner_enabled(ci)
            col = QColor(CORNER_COLORS[ci])
            col.setAlpha(220 if alert and enabled else 160 if enabled else 35)
            p.setPen(QPen(col, arc_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawArc(QRectF(cx - mid_r, cy - mid_r, mid_r * 2, mid_r * 2),
                      int(start * 16), int(span * 16))
            if alert and enabled:
                oc = QColor(col); oc.setAlpha(60)
                p.setPen(QPen(oc, 2))
                pr = outer_r + 5
                p.drawArc(QRectF(cx - pr, cy - pr, pr * 2, pr * 2),
                          int(start * 16), int(span * 16))
            mid_a = math.radians(start + span / 2)
            lc = QColor(CORNER_COLORS[ci]); lc.setAlpha(180 if enabled else 50)
            p.setPen(QPen(lc, 1))
            p.setFont(QFont(FONT_MONO, FONT_TINY, QFont.Weight.Bold))
            p.drawText(int(cx + math.cos(-mid_a) * (outer_r + 14) - 8),
                       int(cy + math.sin(-mid_a) * (outer_r + 14) + 4), CORNER_NAMES[ci])
        p.end()
