"""CameraFeed — tactical camera/EGL tile with local presentation fallback.

Production video is rendered by DeepStream into the parent video_host.  The tile
only paints UI chrome/overlays; it never copies production frames into Qt.
"""
from __future__ import annotations
import os
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QWidget
from PyQt6.QtGui import QPainter, QColor, QPen, QFont, QLinearGradient, QBrush
from style.theme import *

_repaint_tiles: list["CameraFeed"] = []
_repaint_timer = None


def _safe_repaint_tiles() -> None:
    for t in list(_repaint_tiles):
        try:
            if t is not None and t.isVisible():
                t.update()
        except RuntimeError:
            try:
                _repaint_tiles.remove(t)
            except ValueError:
                pass


def _start_repaint() -> None:
    global _repaint_timer
    if _repaint_timer is None:
        _repaint_timer = QTimer()
        _repaint_timer.timeout.connect(_safe_repaint_tiles)
        _repaint_timer.start(500)


class CameraFeed(QWidget):
    def __init__(self, installment_idx: int = 0, is_night: bool = False,
                 video_source: str = "", parent=None):
        super().__init__(parent)
        self.installment_idx = installment_idx
        self.corner_idx = installment_idx // 2
        self.is_night = is_night
        self.video_source = video_source
        self.is_alerting = False
        self.is_active = True
        self.alert_range = 50.0
        self.has_det_box = False
        self.alert_conf = 0.0
        self.alert_sources = []
        self.det_bbox = None  # normalized x1,y1,x2,y2 from DeepStream metadata
        self.is_active = True
        self._visual_state = None
        self.external_video_hole = os.environ.get("RADARS_VIDEO_HOLES", "0") == "1"
        self._ccol = QColor(CORNER_COLORS[self.corner_idx % 4])
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        if self.external_video_hole:
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAutoFillBackground(False)
        if not self.external_video_hole:
            _repaint_tiles.append(self)
            _start_repaint()

    def deleteLater(self):
        if self in _repaint_tiles:
            _repaint_tiles.remove(self)
        super().deleteLater()

    @property
    def label(self) -> str:
        return installment_label(self.installment_idx, self.is_night)

    def win_id(self) -> int:
        return int(self.winId())

    def set_visual_state(self, **state) -> None:
        next_state = tuple(sorted(state.items()))
        if next_state == self._visual_state:
            return
        self._visual_state = next_state
        for key, value in state.items():
            setattr(self, key, value)
        if not self.external_video_hole:
            self.update()

    def paintEvent(self, _ev):
        if self.external_video_hole:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.video_source:
            self._overlay_only(p)
        else:
            self._mock(p)
        p.end()

    def _mock(self, p: QPainter) -> None:
        if self.external_video_hole:
            # A native video hole owns the pixels. Paint only alert/frame chrome;
            # labels under native sinks cause visual shimmer and belong in OSD/infer.
            self._frame(p)
            return
        w, h = self.width(), self.height()
        base = QLinearGradient(0, 0, 0, h)
        base.setColorAt(0, QColor("#031018" if not self.is_night else "#070616"))
        base.setColorAt(1, QColor("#02060A"))
        p.fillRect(self.rect(), QBrush(base))

        # Subtle corner-color wash to make sector ownership readable.
        wash = QColor(self._ccol)
        wash.setAlpha(13)
        g = QLinearGradient(0, 0, w, h)
        g.setColorAt(0, wash)
        clear = QColor(wash); clear.setAlpha(0)
        g.setColorAt(0.55, clear)
        p.fillRect(self.rect(), QBrush(g))

        grid = QColor(PURPLE if self.is_night else TEAL)
        grid.setAlpha(7)
        p.setPen(QPen(grid, 0.5))
        step = max(22, w // 10)
        for x in range(0, w, step):
            p.drawLine(x, 0, x, h)
        for y in range(0, h, step):
            p.drawLine(0, y, w, y)

        cross = QColor(self._ccol)
        cross.setAlpha(15)
        p.setPen(QPen(cross, 0.7))
        cx, cy = w // 2, h // 2
        p.drawLine(cx - 9, cy, cx + 9, cy)
        p.drawLine(cx, cy - 9, cx, cy + 9)

        self._labels(p)
        self._frame(p)

    def _overlay_only(self, p: QPainter) -> None:
        if self.external_video_hole:
            self._frame(p)
            return
        self._labels(p)
        self._frame(p)

    def _labels(self, p: QPainter) -> None:
        chip = len(self.label) * 7 + 9
        bg = QColor(0, 0, 0, 180)
        p.fillRect(0, 0, chip, 16, bg)
        p.setPen(QPen(self._ccol, 1))
        p.setFont(QFont(FONT_MONO, FONT_TINY, QFont.Weight.Bold))
        p.drawText(4, 12, self.label)

    def _frame(self, p: QPainter) -> None:
        w, h = self.width(), self.height()
        if not self.is_active and not self.external_video_hole:
            p.fillRect(self.rect(), QColor(0,0,0,145))
            p.setPen(QPen(QColor(TEXT_DIM), 1))
            p.setFont(QFont(FONT_MONO, FONT_SMALL, QFont.Weight.Bold))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "DISABLED")
        if self.is_alerting and self.is_active:
            col = QColor(RED if self.alert_range < 10 else AMBER)
            col.setAlpha(245)
            p.setPen(QPen(col, 2))
        else:
            bc = QColor(self._ccol)
            bc.setAlpha(48)
            p.setPen(QPen(bc, 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(1, 1, max(0, w - 2), max(0, h - 2))
        if not self.is_alerting or not self.is_active:
            return
        col2 = QColor(RED if self.alert_range < 10 else AMBER)
        col2.setAlpha(175)
        p.setPen(QPen(col2, 2))
        bl = min(18, max(12, w // 5))
        for cx, cy, sx, sy in [(0, 0, 1, 1), (w, 0, -1, 1), (0, h, 1, -1), (w, h, -1, -1)]:
            p.drawLine(cx + sx, cy, cx + sx * bl, cy)
            p.drawLine(cx, cy + sy, cx, cy + sy * bl)
