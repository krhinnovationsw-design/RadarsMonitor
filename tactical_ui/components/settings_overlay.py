"""Settings overlay — simple operator layout and camera assignment."""
from __future__ import annotations
import json
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QPushButton, QLabel
from PyQt6.QtGui import QPainter, QColor
from style.theme import *
from pipeline.state_model import UIStateModel

LAYOUTS=[
    ("8day", "8 CAMERAS", "One day camera per sector"),
    ("8night", "8 IR", "One IR camera per sector"),
    ("4front", "FRONT 4", "Front sectors only"),
    ("4rear", "REAR 4", "Rear sectors only"),
    ("16all", "ALL 16", "Day + IR for every sector"),
]

class SettingsOverlay(QWidget):
    opened=pyqtSignal(); closed=pyqtSignal(); layout_changed=pyqtSignal(str); zmq_command=pyqtSignal(str)
    def __init__(self, model:UIStateModel, parent=None):
        super().__init__(parent)
        self._model=model
        self._slot_buttons=[]
        self.setStyleSheet(f"background:{BG_PANEL};border-top:2px solid {TEAL};")
        self._build(); self.hide()

    def _build(self):
        root=QVBoxLayout(self); root.setContentsMargins(32,22,32,22); root.setSpacing(18)
        hdr=QHBoxLayout()
        title=QLabel("SETTINGS")
        title.setStyleSheet(f"color:{TEAL};font-family:{FONT_MONO};font-size:{FONT_HERO}px;font-weight:bold;background:transparent;letter-spacing:3px;")
        hdr.addWidget(title); hdr.addStretch()
        close=QPushButton("CLOSE"); close.setFixedSize(110,44); close.clicked.connect(self.close_overlay)
        close.setStyleSheet(self._big_btn(False, TEXT_SEC))
        hdr.addWidget(close); root.addLayout(hdr)

        health=QLabel(self._health_text())
        health.setStyleSheet(f"color:{TEXT_PRI};font-family:{FONT_MONO};font-size:{FONT_SMALL}px;background:{BG_CARD};border:1px solid {BORDER};border-radius:5px;padding:10px;")
        root.addWidget(health)
        self._health_lbl=health

        sec=QLabel("1. CHOOSE SCREEN LAYOUT")
        sec.setStyleSheet(self._section_st()); root.addWidget(sec)
        self._layout_buttons={}
        g=QGridLayout(); g.setSpacing(12)
        for i,(key,title,tip) in enumerate(LAYOUTS):
            b=QPushButton(title); b.setFixedSize(170,58); b.setToolTip(tip); b.setCheckable(True)
            b.clicked.connect(lambda _c,k=key:self._pick_layout(k))
            self._layout_buttons[key]=b; g.addWidget(b,i//3,i%3)
        root.addLayout(g)

        sec2=QLabel("2. CAMERA ASSIGNMENT")
        sec2.setStyleSheet(self._section_st()); root.addWidget(sec2)
        explain=QLabel("Tap a slot to cycle the sector. Use DAY/IR buttons on the camera tile itself during operation.")
        explain.setWordWrap(True)
        explain.setStyleSheet(f"color:{TEXT_SEC};font-family:{FONT_UI};font-size:{FONT_SMALL}px;background:transparent;")
        root.addWidget(explain)

        sg=QGridLayout(); sg.setSpacing(10)
        self._slot_buttons=[]
        for i in range(8):
            b=QPushButton(); b.setFixedSize(112,54); b.clicked.connect(lambda _c,slot=i:self._cycle_slot(slot))
            self._slot_buttons.append(b); sg.addWidget(b,i//4,i%4)
        root.addLayout(sg)
        root.addStretch(1)
        self._sync_all()

    def _health_text(self):
        m=self._model
        return f"HEALTH DETAILS  CPU {m.cpu_pct:.0f}%   GPU {m.gpu_pct:.0f}%   TEMP {m.temp_ext_c:.0f}°C   DISK {m.disk_used_pct:.0f}%   REC {'ON' if m.recording else 'OFF'}"

    def _pick_layout(self,key):
        self._model.handle_command({"cmd":"set_layout","layout":key})
        self.layout_changed.emit(key)
        self.zmq_command.emit(json.dumps({"cmd":"set_layout","layout":key}))
        self._sync_all()

    def _cycle_slot(self,slot:int):
        cams=list(self._model.visible_cameras())
        if self._model.custom_grid is None:
            self._model.custom_grid=cams
        if slot>=len(self._model.custom_grid):
            return
        inst,is_night=self._model.custom_grid[slot]
        self._model.custom_grid[slot]=((inst+1)%8,is_night)
        self.zmq_command.emit(json.dumps({"cmd":"set_tile","slot":slot,"installment":(inst+1)%8,"is_night":is_night}))
        self.layout_changed.emit(self._model.camera_layout)
        self._sync_slots()

    def _sync_all(self):
        for k,b in self._layout_buttons.items():
            active=(k==self._model.camera_layout and self._model.custom_grid is None)
            b.setChecked(active); b.setStyleSheet(self._big_btn(active, TEAL))
        self._sync_slots()

    def _sync_slots(self):
        cams=list(self._model.visible_cameras())
        for i,b in enumerate(self._slot_buttons):
            if i<len(cams):
                inst,is_night=cams[i]; col=CORNER_COLORS[inst//2]
                b.setText(f"SLOT {i+1}\n{INST_NAMES[inst]} {'IR' if is_night else 'DAY'}")
                b.setEnabled(True); b.setStyleSheet(self._slot_st(col))
            else:
                b.setText(f"SLOT {i+1}\nEMPTY"); b.setEnabled(False); b.setStyleSheet(self._slot_st(TEXT_DIM, disabled=True))

    def open_overlay(self):
        self._health_lbl.setText(self._health_text())
        self._sync_all(); self.opened.emit(); self.show(); self.raise_()
    def close_overlay(self): self.hide(); self.closed.emit()
    def sync_dynamic_state(self):
        self._health_lbl.setText(self._health_text())
    def paintEvent(self,ev):
        p=QPainter(self); p.fillRect(self.rect(), QColor(3,10,17,245))
        super().paintEvent(ev)
    @staticmethod
    def _section_st():
        return f"color:{TEXT_SEC};font-family:{FONT_MONO};font-size:{FONT_SMALL}px;font-weight:bold;background:transparent;letter-spacing:2px;"
    @staticmethod
    def _big_btn(active:bool,col:str):
        bg=f"{col}22" if active else BG_CARD; bd=col if active else BORDER; fg=col if active else TEXT_PRI
        return f"QPushButton{{background:{bg};color:{fg};border:{2 if active else 1}px solid {bd};border-radius:5px;font-family:{FONT_MONO};font-size:{FONT_MED}px;font-weight:bold;letter-spacing:1px;}}"
    @staticmethod
    def _slot_st(col:str, disabled=False):
        if disabled:
            return f"QPushButton{{background:{BG};color:{TEXT_DIM};border:1px solid {BORDER};border-radius:5px;font-family:{FONT_MONO};font-size:{FONT_SMALL}px;font-weight:bold;}}"
        return f"QPushButton{{background:{BG_CARD};color:{TEXT_PRI};border:1px solid {BORDER};border-left:4px solid {col};border-radius:5px;font-family:{FONT_MONO};font-size:{FONT_SMALL}px;font-weight:bold;}}"
