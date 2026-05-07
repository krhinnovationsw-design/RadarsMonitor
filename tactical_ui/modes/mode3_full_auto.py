"""Mode 3 — Auto. Full CONTENT_H tiles. No header stealing height."""
from __future__ import annotations
import os
import time
from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtWidgets import (QWidget,QStackedLayout,QGridLayout,QHBoxLayout,QVBoxLayout,QLabel)
from style.theme import *
from pipeline.state_model import UIStateModel,AlertState
from components.camera_tile import CameraFeed

_GRID=0;_SINGLE=1;_SPLIT=2;_QUAD=3;RESET_S=5


def _alert_is_night(alert:AlertState|None)->bool:
    if alert is None:
        return False
    sources={str(src).lower() for src in alert.sources}
    return bool(sources & {"ir","night","thermal"}) and not bool(sources & {"day","cam"})


class Mode3FullAuto(QWidget):
    def __init__(self,model:UIStateModel,parent=None):
        super().__init__(parent)
        self._model=model;self._state=_GRID;self._ticks=0;self._status_text=None
        self._selected_keys:list[tuple[str,int]]=[]
        self._last_selection_change=0.0
        QTimer(self,timeout=self._reset_tick,interval=1000).start()
        self._stack=QStackedLayout(self);self._stack.setContentsMargins(0,0,0,0)
        self._wgrid=self._mk_grid();self._wsingle=self._mk_single()
        self._wsplit=self._mk_split();self._wquad=self._mk_quad()
        for w in [self._wgrid,self._wsingle,self._wsplit,self._wquad]: self._stack.addWidget(w)
        self._status=QLabel("AUTO: IDLE — monitoring all armed sectors", self)
        self._status.setGeometry(8,8,360,28)
        self._status.setStyleSheet(f"background:rgba(0,0,0,190);color:{TEAL};border:1px solid {BORDER_LIT};border-radius:3px;padding-left:8px;font-family:{FONT_MONO};font-size:{FONT_SMALL}px;font-weight:bold;")
        self._video_holes_mode = os.environ.get("RADARS_VIDEO_HOLES", "0") == "1"
        if self._video_holes_mode:
            self._status.hide()
        self._status.raise_()

    def refresh(self):
        m=self._model;alerts=self._auto_alerts(m.alerts)
        if m.motion_state!="PARKED" or not alerts: target=_GRID
        elif len(alerts)==1: target=_SINGLE
        elif len(alerts)==2: target=_SPLIT
        else: target=_QUAD
        if target!=_GRID: self._ticks=0
        if target!=self._state: self._state=target;self._stack.setCurrentIndex(target)
        txt = "AUTO: IDLE — monitoring all armed sectors" if target==_GRID else (f"AUTO: FOLLOWING {len(alerts)} ALERT" + ("S" if len(alerts)!=1 else ""))
        if txt != self._status_text:
            self._status_text = txt
            self._status.setText(txt)
        if self._video_holes_mode:
            self._status.hide()
        else:
            self._status.raise_()
        self._update(alerts)

    @staticmethod
    def _alert_key(alert:AlertState)->tuple[str,int]:
        return (str(alert.track_id), int(alert.installment))

    def _stable_alerts(self,alerts:list[AlertState],limit:int)->list[AlertState]:
        by_key={self._alert_key(a):a for a in alerts}
        kept=[by_key[k] for k in self._selected_keys if k in by_key]
        kept_keys={self._alert_key(a) for a in kept}
        candidates=sorted((a for a in alerts if self._alert_key(a) not in kept_keys),key=lambda a:(a.range_m,-a.conf))
        selected=(kept+candidates)[:limit]
        next_keys=[self._alert_key(a) for a in selected]
        now=time.monotonic()
        # Avoid native-window churn when alert ordering jitters frame to frame.
        if next_keys!=self._selected_keys and (not self._selected_keys or now-self._last_selection_change>0.8):
            self._selected_keys=next_keys
            self._last_selection_change=now
            return selected
        if self._selected_keys:
            stable=[by_key[k] for k in self._selected_keys if k in by_key][:limit]
            if len(stable)<limit:
                stable=(stable+candidates)[:limit]
            return stable
        return selected

    def _auto_alerts(self,alerts:list[AlertState])->list[AlertState]:
        best_by_installment:dict[int,AlertState]={}
        for alert in alerts:
            current=best_by_installment.get(alert.installment)
            if current is None or self._alert_rank(alert)>self._alert_rank(current):
                best_by_installment[alert.installment]=alert
        return sorted(best_by_installment.values(),key=lambda a:(a.range_m,-a.conf))

    @staticmethod
    def _alert_rank(alert:AlertState)->tuple[int,float,float]:
        sources={str(src).lower() for src in alert.sources}
        has_day=bool(sources & {"day","cam"})
        has_ir=bool(sources & {"ir","night","thermal"})
        # If day and IR both claim the same physical camera, prefer day for
        # operator following; it is usually less ambiguous in the cockpit view.
        source_rank=2 if has_day else 1 if has_ir else 0
        return (source_rank,float(alert.conf),-float(alert.range_m))

    def _reset_tick(self):
        if self._state!=_GRID and not self._model.alerts:
            self._ticks+=1
            if self._ticks>=RESET_S: self._state=_GRID;self._stack.setCurrentIndex(_GRID);self._ticks=0
        else: self._ticks=0

    def _mk_grid(self):
        w=QWidget();g=QGridLayout(w);g.setContentsMargins(2,2,2,2);g.setSpacing(2);tiles=[]
        for r in range(2):
            for c in range(4):
                idx=r*4+c
                t=CameraFeed(installment_idx=idx%8,is_night=False,video_source="egl" if self._model.production_video else "")
                g.addWidget(t,r,c);tiles.append(t)
        for i in range(4): g.setColumnStretch(i,1)
        for i in range(2): g.setRowStretch(i,1)
        w.setProperty("tiles",tiles);return w

    def _mk_single(self):
        # Full height — no header bar eating space
        w=QWidget();v=QVBoxLayout(w);v.setContentsMargins(0,0,0,0);v.setSpacing(0)
        t=CameraFeed(installment_idx=0,video_source="egl" if self._model.production_video else "")
        v.addWidget(t,1)
        w.setProperty("tile",t);return w

    def _mk_split(self):
        w=QWidget();h=QHBoxLayout(w);h.setContentsMargins(2,2,2,2);h.setSpacing(2);tiles=[]
        for _ in range(2):
            t=CameraFeed(installment_idx=0,video_source="egl" if self._model.production_video else "")
            h.addWidget(t,1);tiles.append(t)
        w.setProperty("tiles",tiles);return w

    def _mk_quad(self):
        w=QWidget();g=QGridLayout(w);g.setContentsMargins(2,2,2,2);g.setSpacing(2);tiles=[]
        for r in range(2):
            for c in range(2):
                t=CameraFeed(installment_idx=0,video_source="egl" if self._model.production_video else "")
                g.addWidget(t,r,c);tiles.append(t)
        for i in range(2): g.setColumnStretch(i,1);g.setRowStretch(i,1)
        w.setProperty("tiles",tiles);return w

    def _update(self,alerts:list[AlertState]):
        m=self._model
        if self._state==_GRID:
            self._selected_keys=[]
            for i,tile in enumerate(self._wgrid.property("tiles") or []):
                inst=i%8; a=m.installment_alert(inst); en=m.installment_enabled[inst]
                is_alerting=(a is not None) and en
                is_night=_alert_is_night(a)
                tile.set_visual_state(
                    installment_idx=inst,
                    corner_idx=inst//2,
                    is_night=is_night,
                    is_alerting=is_alerting,
                    alert_range=a.range_m if a else 50.0,
                    has_det_box=False,
                    alert_conf=a.conf if a else 0.0,
                    alert_sources=tuple(a.sources) if a else (),
                    det_bbox=None,
                    is_active=en,
                )
        elif self._state==_SINGLE and alerts:
            a=self._stable_alerts(alerts,1)[0];tile=self._wsingle.property("tile")
            tile.set_visual_state(
                installment_idx=a.installment,
                corner_idx=a.corner,
                is_night=_alert_is_night(a),
                is_alerting=True,
                alert_range=a.range_m,
                has_det_box=False,
                alert_conf=a.conf,
                alert_sources=tuple(a.sources),
                det_bbox=None,
                is_active=True,
            )
        elif self._state==_SPLIT and len(alerts)>=2:
            for tile,a in zip(self._wsplit.property("tiles") or [],self._stable_alerts(alerts,2)):
                tile.set_visual_state(
                    installment_idx=a.installment,
                    corner_idx=a.corner,
                    is_night=_alert_is_night(a),
                    is_alerting=True,
                    alert_range=a.range_m,
                    has_det_box=False,
                    alert_conf=a.conf,
                    alert_sources=tuple(a.sources),
                    det_bbox=None,
                    is_active=True,
                )
        elif self._state==_QUAD:
            sa=self._stable_alerts(alerts,4);tiles=self._wquad.property("tiles") or []
            for tile,a in zip(tiles,sa[:4]):
                tile.set_visual_state(
                    installment_idx=a.installment,
                    corner_idx=a.corner,
                    is_night=_alert_is_night(a),
                    is_alerting=True,
                    alert_range=a.range_m,
                    has_det_box=False,
                    alert_conf=a.conf,
                    alert_sources=tuple(a.sources),
                    det_bbox=None,
                    is_active=True,
                )
            for tile in tiles[len(sa):]:
                tile.set_visual_state(is_alerting=False, has_det_box=False)
