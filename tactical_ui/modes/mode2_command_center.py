"""Mode 2 — simplified radar view with side cameras and per-tile DAY/IR toggles."""
from __future__ import annotations
import json
import os
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QWidget, QHBoxLayout, QVBoxLayout, QPushButton, QGridLayout
from style.theme import *
from pipeline.state_model import UIStateModel
from components.radar_overlay import RadarOverlay
from components.camera_tile import CameraFeed

CAM_W=176

class Mode2CommandCenter(QWidget):
    zmq_command = pyqtSignal(str)
    opaque_mode_page = True
    def __init__(self,model:UIStateModel,parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        self.setStyleSheet(f"background:#02070D;")
        self._model=model; self._slots=[]
        lay=QHBoxLayout(self); lay.setContentsMargins(0,0,0,0); lay.setSpacing(0)
        left=self._col([0,4]); left.setFixedWidth(CAM_W); lay.addWidget(left)
        radar_host=QWidget()
        self._radar_host=radar_host
        radar_host.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
        radar_host.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors, True)
        radar_host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        radar_host.setStyleSheet(f"background:#02070D;border-left:1px solid {BORDER};border-right:1px solid {BORDER};")
        radar_lay=QVBoxLayout(radar_host); radar_lay.setContentsMargins(0,0,0,0); radar_lay.setSpacing(0)
        self._radar=RadarOverlay(model); radar_lay.addWidget(self._radar,1)
        lay.addWidget(radar_host,1)
        right=self._col([2,6]); right.setFixedWidth(CAM_W); lay.addWidget(right)

    def raise_radar_surface(self):
        self._radar.show()
        self._radar_host.show()
        self._radar_host.raise_()
        self._radar.raise_()
        self._radar.update()

    def hide_radar_surface(self):
        self._radar.hide()
        self._radar_host.lower()
        self._radar_host.hide()

    def update_radar_scope(self):
        self._radar.reload_config()

    def refresh(self):
        m=self._model
        for slot in self._slots:
            inst=slot.feed.installment_idx
            a=m.installment_alert(inst); en=m.installment_enabled[inst]
            tile=slot.feed
            is_alerting=(a is not None) and en
            tile.set_visual_state(
                is_alerting=is_alerting,
                alert_range=a.range_m if a else 50.0,
                alert_conf=a.conf if a else 0.0,
                alert_sources=tuple(a.sources) if a else (),
                det_bbox=None,
                has_det_box=False,
                is_active=en,
            )
        self._radar.update()

    def _col(self, insts):
        w=QWidget(); w.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True); w.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True); w.setAutoFillBackground(False); w.setStyleSheet(f"background:transparent;border:1px solid {BORDER};")
        vl=QVBoxLayout(w); vl.setContentsMargins(3,3,3,3); vl.setSpacing(3)
        # show two installments per side by default, vertically large and readable
        for inst in insts:
            for real_inst in (inst, inst+1):
                s=_RadarCamSlot(real_inst, self._model.production_video)
                s.toggle_requested.connect(self._on_toggle)
                vl.addWidget(s,1); self._slots.append(s)
        return w

    def _on_toggle(self, inst:int, is_night:bool):
        self.zmq_command.emit(json.dumps({"cmd":"set_radar_side_tile","installment":inst,"is_night":is_night}))

class _RadarCamSlot(QWidget):
    toggle_requested=pyqtSignal(int,bool)
    def __init__(self, inst:int, production_video=False, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setStyleSheet("background:transparent;")
        self._night=False
        lay=QGridLayout(self); lay.setContentsMargins(0,0,0,0); lay.setSpacing(0)
        self.feed=CameraFeed(installment_idx=inst,is_night=False,video_source="egl" if production_video else "")
        self.feed.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self.feed,0,0)
        self._btn=QPushButton("DAY")
        self._btn.setFixedSize(44,22); self._btn.setParent(self); self._btn.clicked.connect(self._toggle)
        self._btn.setStyleSheet(self._st())
        self._video_holes_mode = os.environ.get("RADARS_VIDEO_HOLES", "0") == "1"
        if self._video_holes_mode:
            self._btn.hide()
    def resizeEvent(self,ev):
        super().resizeEvent(ev)
        if self._video_holes_mode:
            self._btn.hide()
            return
        self._btn.move(max(4,self.width()-50), max(4,self.height()-28)); self._btn.raise_()
    def _toggle(self):
        self._night=not self._night; self.feed.is_night=self._night
        self._btn.setText("IR" if self._night else "DAY"); self._btn.setStyleSheet(self._st()); self.feed.update()
        self.toggle_requested.emit(self.feed.installment_idx,self._night)
    def _st(self):
        col=PURPLE if self._night else TEAL; bg=PURPLE_DIM if self._night else TEAL_DIM
        return f"QPushButton{{background:{bg};color:{col};border:1px solid {col};border-radius:3px;font-family:{FONT_MONO};font-size:{FONT_TINY}px;font-weight:bold;}}"
