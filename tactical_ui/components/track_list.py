"""TrackList v4 — compact sorted sidebar."""
from __future__ import annotations
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QLabel,
                              QFrame, QScrollArea, QHBoxLayout)
from PyQt6.QtGui import QFont
from style.theme import *
from pipeline.state_model import UIStateModel, TrackState


class TrackList(QWidget):
    def __init__(self, model: UIStateModel, parent=None):
        super().__init__(parent)
        self._model = model
        self.setStyleSheet(f"background:{BG_PANEL};border-left:1px solid {BORDER};")
        root = QVBoxLayout(self); root.setContentsMargins(0, 0, 0, 0); root.setSpacing(0)
        self._hdr = QLabel("  TRACKS")
        self._hdr.setFixedHeight(20)
        self._hdr.setStyleSheet(
            f"background:{BG_CARD};color:{TEAL};font-family:{FONT_MONO};"
            f"font-size:{FONT_TINY}px;font-weight:bold;"
            f"border-bottom:1px solid {BORDER};padding-left:6px;")
        root.addWidget(self._hdr)
        scroll = QScrollArea(); scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea{border:none;background:transparent;}")
        root.addWidget(scroll, 1)
        self._body = QWidget()
        self._blay = QVBoxLayout(self._body)
        self._blay.setContentsMargins(0, 0, 0, 0); self._blay.setSpacing(0)
        self._blay.addStretch(); scroll.setWidget(self._body)

    def refresh(self):
        tracks = sorted(self._model.tracks, key=lambda t: t.range_m)
        n = len(tracks)
        self._hdr.setText(f"  TRACKS  ·  {n}")
        while self._blay.count():
            item = self._blay.takeAt(0)
            if item.widget(): item.widget().deleteLater()
        if not tracks:
            e = QLabel("  NO ACTIVE TRACKS"); e.setFixedHeight(32)
            e.setStyleSheet(f"color:{TEXT_DIM};font-family:{FONT_MONO};"
                            f"font-size:{FONT_TINY}px;background:transparent;")
            self._blay.addWidget(e)
        else:
            for t in tracks: self._blay.addWidget(_Row(t))
        self._blay.addStretch()


class _Row(QFrame):
    def __init__(self, t: TrackState):
        super().__init__()
        self.setFixedHeight(46)
        col = RED if t.range_m < 10 else AMBER if t.range_m < 25 else CORNER_COLORS[t.corner]
        alert = t.range_m < 35
        self.setStyleSheet(
            f"QFrame{{background:{'#140608' if alert else BG_PANEL};"
            f"border-left:3px solid {col};"
            f"border-bottom:1px solid {BORDER};}}")
        lay = QVBoxLayout(self); lay.setContentsMargins(8, 3, 8, 3); lay.setSpacing(2)
        r1 = QHBoxLayout(); r1.setSpacing(4)
        dot = QLabel("●")
        dot.setStyleSheet(f"color:{col};font-size:8px;background:transparent;")
        r1.addWidget(dot)
        cn = QLabel(CORNER_FULL[t.corner].upper())
        cn.setStyleSheet(f"color:{TEXT_SEC};font-family:{FONT_MONO};"
                         f"font-size:{FONT_TINY}px;background:transparent;")
        r1.addWidget(cn, 1)
        rng = QLabel(f"{t.range_m:.1f}m")
        rng.setStyleSheet(f"color:{col};font-family:{FONT_MONO};font-size:{FONT_MED}px;"
                          f"font-weight:bold;background:transparent;")
        r1.addWidget(rng); lay.addLayout(r1)
        r2 = QHBoxLayout(); r2.setSpacing(4)
        src = QLabel("+".join(t.sources).upper())
        src.setStyleSheet(f"color:{TEXT_DIM};font-family:{FONT_MONO};"
                          f"font-size:{FONT_TINY}px;background:transparent;")
        r2.addWidget(src, 1)
        pct = QLabel(f"{int(t.conf * 100)}%")
        pct.setStyleSheet(f"color:{TEXT_SEC};font-family:{FONT_MONO};"
                          f"font-size:{FONT_TINY}px;background:transparent;")
        r2.addWidget(pct); lay.addLayout(r2)
