
"""BottomBar — final operator bar: modes, sectors, health, settings, motion, clock."""
from __future__ import annotations
import json, logging
from datetime import datetime
from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import QWidget, QHBoxLayout, QPushButton, QLabel, QFrame
from style.theme import *

logger = logging.getLogger(__name__)
INST_COLORS=[TEAL,TEAL,GREEN,GREEN,AMBER,AMBER,PURPLE,PURPLE]

class BottomBar(QWidget):
    mode_selected   = pyqtSignal(int)
    settings_opened = pyqtSignal()
    zmq_command     = pyqtSignal(str)

    def __init__(self, model, parent=None):
        super().__init__(parent)
        self._model = model
        self.setFixedHeight(BAR_H)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"background:{BG_PANEL};border-top:1px solid {BORDER_LIT};")
        lay = QHBoxLayout(self); lay.setContentsMargins(8,6,8,6); lay.setSpacing(4)

        self._view_btns=[]
        for mid,lbl in [(1,"GRID"),(2,"RADAR"),(3,"AUTO")]:
            btn=QPushButton(lbl); btn.setCheckable(True); btn.setFixedSize(74,44)
            btn.clicked.connect(lambda _c,m=mid: self.mode_selected.emit(m))
            lay.addWidget(btn); self._view_btns.append(btn)
        self.set_mode(1)
        lay.addWidget(self._sep())

        self._sec_btns=[]
        for idx in range(8):
            btn=QPushButton(INST_NAMES[idx]); btn.setCheckable(True); btn.setChecked(True)
            btn.setFixedSize(48,44); btn.setToolTip(f"{INST_FULL[idx]} — tap to enable/disable")
            btn.clicked.connect(lambda _c,i=idx: self._toggle(i))
            lay.addWidget(btn); self._sec_btns.append(btn)
            if idx in (1,3,5): lay.addSpacing(8)
        lay.addWidget(self._sep())

        self._health_dot=QLabel("●")
        self._health_dot.setFixedSize(28,32); self._health_dot.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self._health_dot)
        self._health=QLabel("SYSTEM OK")
        self._health.setFixedSize(96,32); self._health.setAlignment(Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self._health)
        lay.addStretch(1)

        self._set_btn=QPushButton("SETTINGS"); self._set_btn.setFixedSize(100,44)
        self._set_btn.clicked.connect(self.settings_opened.emit)
        lay.addWidget(self._set_btn)
        lay.addWidget(self._sep())

        self._motion_badge=QLabel("PARKED"); self._motion_badge.setFixedSize(94,34)
        self._motion_badge.setAlignment(Qt.AlignmentFlag.AlignCenter); lay.addWidget(self._motion_badge)
        self._clock=QLabel("00:00:00"); self._clock.setFixedWidth(84)
        self._clock.setStyleSheet(f"color:{TEAL};font-family:{FONT_MONO};font-size:{FONT_LARGE}px;font-weight:bold;background:transparent;")
        lay.addWidget(self._clock)

        self._health_st = f"QLabel{{color:{TEXT_PRI};font-family:{FONT_MONO};font-size:{FONT_SMALL}px;font-weight:bold;background:transparent;}}"
        self._health.setStyleSheet(self._health_st)

        QTimer(self, timeout=self._tick_clock, interval=1000).start(); self._tick_clock(); self.refresh(model)

    def set_mode(self, mode:int):
        for i,b in enumerate(self._view_btns,1):
            b.setChecked(i==mode); b.setStyleSheet(self._btn_st(i==mode, TEAL))

    def set_motion(self, state:str):
        self._motion_badge.setText(state); self._motion_badge.setStyleSheet(self._motion_st(state))

    def refresh(self, m):
        warn = m.cpu_pct>80 or m.gpu_pct>92 or m.temp_ext_c>70 or m.disk_used_pct>85
        bad = m.cpu_pct>92 or m.gpu_pct>97 or m.temp_ext_c>78 or m.disk_used_pct>93
        txt = "SYSTEM BAD" if bad else ("SYSTEM WARN" if warn else "SYSTEM OK")
        hc = RED if bad else (AMBER if warn else GREEN)
        self._health.setText(txt)
        self._health.setToolTip(f"CPU {m.cpu_pct:.0f}% | GPU {m.gpu_pct:.0f}% | Temp {m.temp_ext_c:.0f}°C | Disk {m.disk_used_pct:.0f}% | Recording {m.recording}")
        self._health_dot.setStyleSheet(f"QLabel{{color:{hc};font-family:{FONT_MONO};font-size:24px;font-weight:bold;background:transparent;}}")
        for idx,btn in enumerate(self._sec_btns):
            en=m.installment_enabled[idx]
            btn.setChecked(en); btn.setStyleSheet(self._sec_st(en, INST_COLORS[idx]))

    def _tick_clock(self): self._clock.setText(datetime.now().strftime("%H:%M:%S"))

    def _toggle(self, idx:int):
        en=not self._model.installment_enabled[idx]
        self._model.set_installment_enabled(idx,en)
        cmd={"cmd":"enable_installment" if en else "disable_installment","installment":idx}
        self.zmq_command.emit(json.dumps(cmd)); self.refresh(self._model)
        logger.info("Sector %s %s", INST_NAMES[idx], "ON" if en else "OFF")

    @staticmethod
    def _sep():
        f=QFrame(); f.setFrameShape(QFrame.Shape.VLine); f.setFixedWidth(1); f.setStyleSheet(f"background:{BORDER};margin:3px 4px;"); return f
    @staticmethod
    def _btn_st(active, col):
        bg=f"{col}22" if active else BG_PANEL; fg=col if active else TEXT_SEC; bd=col if active else BORDER
        return f"QPushButton{{background:{bg};color:{fg};border:1px solid {bd};border-radius:4px;font-family:{FONT_MONO};font-size:{FONT_SMALL}px;font-weight:bold;letter-spacing:1px;}}"
    @staticmethod
    def _sec_st(active, col):
        if active:
            return f"QPushButton{{background:{col}18;color:{col};border:1px solid {col};border-radius:4px;font-family:{FONT_MONO};font-size:{FONT_SMALL}px;font-weight:bold;}}"
        return f"QPushButton{{background:{BG};color:{TEXT_DIM};border:1px solid {BORDER};border-radius:4px;font-family:{FONT_MONO};font-size:{FONT_SMALL}px;font-weight:bold;text-decoration:line-through;}}"
    @staticmethod
    def _motion_st(s):
        col=GREEN if s=="PARKED" else (RED if s=="MOVING" else AMBER); bg=GREEN_DIM if s=="PARKED" else (RED_DIM if s=="MOVING" else AMBER_DIM)
        return f"QLabel{{background:{bg};color:{col};border:1px solid {col};border-radius:4px;font-family:{FONT_MONO};font-size:{FONT_MED}px;font-weight:bold;}}"
