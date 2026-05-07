"""Mode 1 — operator camera grid and focused camera view."""
from __future__ import annotations
import json
import os
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QWidget, QGridLayout, QStackedLayout, QVBoxLayout, QHBoxLayout, QPushButton, QLabel
from style.theme import *
from pipeline.state_model import UIStateModel
from components.camera_tile import CameraFeed


class Mode1HumanLoop(QWidget):
    tile_changed = pyqtSignal(int, int, bool)  # slot, installment, is_night

    def __init__(self, model: UIStateModel, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setStyleSheet("background:transparent;")
        self._model = model
        self._slots: list[_CamSlot] = []
        self._expanded = -1
        self._expanded_inst = 0
        self._expanded_night = False

        self._stack = QStackedLayout(self)
        self._stack.setContentsMargins(0, 0, 0, 0)

        self._grid_w = QWidget()
        self._grid_w.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._grid_w.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self._grid_w.setAutoFillBackground(False)
        self._grid_w.setStyleSheet("background:transparent;")
        self._grid_w.setFixedHeight(CONTENT_H)
        self._grid_l = QGridLayout(self._grid_w)
        self._grid_l.setContentsMargins(2, 2, 2, 2)
        self._grid_l.setSpacing(2)

        self._expand_w = QWidget()
        self._expand_w.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._expand_w.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self._expand_w.setAutoFillBackground(False)
        self._expand_w.setStyleSheet("background:transparent;")
        self._expand_vl = QVBoxLayout(self._expand_w)
        self._expand_vl.setContentsMargins(0, 0, 0, 0)
        self._expand_vl.setSpacing(0)
        self._expanded_tile: CameraFeed | None = None

        self._focus_bar = QWidget()
        self._focus_bar.setFixedHeight(48)
        self._focus_bar.setStyleSheet(f"background:{BG_PANEL};border-top:1px solid {BORDER_LIT};")
        hb = QHBoxLayout(self._focus_bar)
        hb.setContentsMargins(8, 6, 8, 6)
        hb.setSpacing(8)
        self._focus_lbl = QLabel("FOCUS")
        self._focus_lbl.setFixedWidth(210)
        self._focus_lbl.setStyleSheet(f"color:{TEXT_PRI};font-family:{FONT_MONO};font-size:{FONT_SMALL}px;font-weight:bold;background:transparent;")
        hb.addWidget(self._focus_lbl)
        self._day_btn = QPushButton("DAY")
        self._ir_btn = QPushButton("IR")
        for b in (self._day_btn, self._ir_btn):
            b.setCheckable(True)
            b.setFixedSize(78, 34)
            hb.addWidget(b)
        self._day_btn.clicked.connect(lambda: self._set_expanded_night(False))
        self._ir_btn.clicked.connect(lambda: self._set_expanded_night(True))
        hint = QLabel("tap camera image to return")
        hint.setStyleSheet(f"color:{TEXT_DIM};font-family:{FONT_MONO};font-size:{FONT_TINY}px;background:transparent;")
        hb.addWidget(hint, 1)

        self._stack.addWidget(self._grid_w)
        self._stack.addWidget(self._expand_w)
        self.rebuild()

    def rebuild(self):
        for s in self._slots:
            s.deleteLater()
        self._slots.clear()
        while self._grid_l.count():
            item = self._grid_l.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        cams = self._model.visible_cameras()
        n = len(cams)
        if n <= 4:
            cols, rows = 2, 2
        elif n <= 8:
            cols, rows = 4, 2
        elif n <= 12:
            cols, rows = 4, 3
        else:
            cols, rows = 4, 4

        for idx, (inst, is_night) in enumerate(cams[:cols * rows]):
            slot = _CamSlot(idx, inst, is_night, self._model.production_video)
            slot.expand_requested.connect(self._expand)
            slot.toggle_requested.connect(self._on_toggle)
            self._grid_l.addWidget(slot, idx // cols, idx % cols)
            self._slots.append(slot)

        self._grid_w.setFixedHeight(CONTENT_H)
        self._grid_w.setMinimumHeight(CONTENT_H)
        for c in range(4):
            self._grid_l.setColumnStretch(c, 1 if c < cols else 0)
        for r in range(4):
            self._grid_l.setRowStretch(r, 1 if r < rows else 0)

    def refresh(self):
        m = self._model
        cams = m.visible_cameras()
        if len(cams) != len(self._slots) and self._expanded < 0:
            self.rebuild()
            return

        for idx, slot in enumerate(self._slots):
            if idx >= len(cams):
                break
            inst, _ = cams[idx]
            self._apply_tile_state(slot.feed, inst)

        if self._expanded >= 0 and self._expanded_tile:
            self._apply_tile_state(self._expanded_tile, self._expanded_inst)

    def _apply_tile_state(self, tile: CameraFeed, inst: int):
        a = self._model.installment_alert(inst)
        enabled = self._model.installment_enabled[inst]
        is_alerting = (a is not None) and enabled
        tile.set_visual_state(
            installment_idx=inst,
            corner_idx=inst // 2,
            is_alerting=is_alerting,
            alert_range=a.range_m if a else 50.0,
            has_det_box=False,
            alert_conf=a.conf if a else 0.0,
            alert_sources=tuple(a.sources) if a else (),
            det_bbox=None,
            is_active=enabled,
        )

    def _expand(self, idx: int):
        cams = self._model.visible_cameras()
        if idx >= len(cams):
            return
        inst, is_night = cams[idx]
        self._expanded = idx
        self._expanded_inst = inst
        self._expanded_night = is_night
        self._rebuild_focus_tile()
        self._stack.setCurrentIndex(1)

    def _rebuild_focus_tile(self):
        while self._expand_vl.count():
            item = self._expand_vl.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._expanded_tile = CameraFeed(
            installment_idx=self._expanded_inst,
            is_night=self._expanded_night,
            
            video_source="egl" if self._model.production_video else "",
        )
        self._expanded_tile.mousePressEvent = lambda ev: self.collapse()
        self._apply_tile_state(self._expanded_tile, self._expanded_inst)
        self._expand_vl.addWidget(self._expanded_tile, 1)
        self._sync_focus_bar()
        self._expand_vl.addWidget(self._focus_bar)

    def _sync_focus_bar(self):
        self._focus_lbl.setText(f"{INST_FULL[self._expanded_inst]}  ·  {'IR' if self._expanded_night else 'DAY'}")
        self._day_btn.setChecked(not self._expanded_night)
        self._ir_btn.setChecked(self._expanded_night)
        self._day_btn.setStyleSheet(self._focus_btn_st(not self._expanded_night, TEAL))
        self._ir_btn.setStyleSheet(self._focus_btn_st(self._expanded_night, PURPLE))

    def _set_expanded_night(self, is_night: bool):
        if self._expanded < 0:
            return
        self._expanded_night = is_night
        if self._expanded_tile:
            self._expanded_tile.is_night = is_night
            self._expanded_tile.update()
        cams = list(self._model.visible_cameras())
        if self._expanded < len(cams):
            cams[self._expanded] = (self._expanded_inst, is_night)
            self._model.custom_grid = cams
        self._sync_focus_bar()
        self.tile_changed.emit(self._expanded, self._expanded_inst, is_night)

    def collapse(self):
        self._expanded = -1
        self._expanded_tile = None
        self._stack.setCurrentIndex(0)
        self.rebuild()

    def _on_toggle(self, slot_idx: int, inst: int, is_night: bool):
        cams = list(self._model.visible_cameras())
        if slot_idx < len(cams):
            cams[slot_idx] = (inst, is_night)
            self._model.custom_grid = cams
        self.tile_changed.emit(slot_idx, inst, is_night)

    @staticmethod
    def _focus_btn_st(active: bool, col: str) -> str:
        if active:
            return f"QPushButton{{background:{col}25;color:{col};border:2px solid {col};border-radius:4px;font-family:{FONT_MONO};font-size:{FONT_SMALL}px;font-weight:bold;}}"
        return f"QPushButton{{background:{BG_CARD};color:{TEXT_SEC};border:1px solid {BORDER};border-radius:4px;font-family:{FONT_MONO};font-size:{FONT_SMALL}px;font-weight:bold;}}"


class _CamSlot(QWidget):
    expand_requested = pyqtSignal(int)
    toggle_requested = pyqtSignal(int, int, bool)

    def __init__(self, slot_idx: int, inst_idx: int, is_night: bool, production_video: bool = False, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setStyleSheet("background:transparent;")
        self._slot = slot_idx
        self._inst = inst_idx
        self._night = is_night
        lay = QGridLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.feed = CameraFeed(installment_idx=inst_idx, is_night=is_night, video_source="egl" if production_video else "")
        self.feed.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self.feed, 0, 0)
        self._tbtn = QPushButton("IR" if is_night else "D")
        self._tbtn.setFixedSize(24, 16)
        self._tbtn.setParent(self)
        self._tbtn.setStyleSheet(self._toggle_st())
        self._tbtn.raise_()
        self._tbtn.clicked.connect(self._do_toggle)
        self._video_holes_mode = os.environ.get("RADARS_VIDEO_HOLES", "0") == "1"
        if self._video_holes_mode:
            self._tbtn.hide()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        w, h = self.width(), self.height()
        if self._video_holes_mode:
            self._tbtn.hide()
            return
        if w > 28 and h > 32:
            self._tbtn.move(w - 28, h - 34)
        self._tbtn.raise_()

    def mousePressEvent(self, ev):
        if not self._tbtn.geometry().contains(ev.pos()):
            self.expand_requested.emit(self._slot)

    def _do_toggle(self):
        self._night = not self._night
        self.feed.is_night = self._night
        self._tbtn.setText("IR" if self._night else "D")
        self._tbtn.setStyleSheet(self._toggle_st())
        self.feed.update()
        self.toggle_requested.emit(self._slot, self._inst, self._night)

    def _toggle_st(self):
        col = PURPLE if self._night else TEAL
        bg = PURPLE_DIM if self._night else TEAL_DIM
        return f"QPushButton{{background:{bg};color:{col};border:1px solid {col};border-radius:2px;font-family:{FONT_MONO};font-size:7px;font-weight:bold;}}"
