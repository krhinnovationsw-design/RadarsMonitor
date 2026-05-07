from __future__ import annotations
import json, time
from dataclasses import dataclass, asdict
from pathlib import Path
from PyQt6.QtCore import QPoint, QRect, Qt
from PyQt6.QtGui import QColor, QPainter, QPen, QFont
from PyQt6.QtWidgets import QWidget

SCREEN_W=1024; SCREEN_H=768; BAR_H=56; CONTENT_H=SCREEN_H-BAR_H
TEAL="#00BCD4"; AMBER="#EDA800"; RED="#E8193C"; PURPLE="#6E28E0"; GREEN="#00D97A"
SNAPSHOT_PATH=Path("/tmp/radarsmonitor/current_layout_snapshot.json")

@dataclass
class VideoRegion:
    slot:int; stream_id:int; installment:int; is_night:bool; label:str
    x:int; y:int; w:int; h:int; z:int; mode_role:str; visible:bool=True

def stream_id_for(installment:int, is_night:bool)->int:
    return int(installment)*2+(1 if is_night else 0)

def safe_label(feed:QWidget, installment:int, is_night:bool)->str:
    try:
        return str(feed.label)
    except Exception:
        names=["FL-A","FL-B","FR-A","FR-B","RL-A","RL-B","RR-A","RR-B"]
        base=names[installment] if 0 <= installment < len(names) else f"CAM-{installment}"
        return f"{base}-{'IR' if is_night else 'D'}"

def rect_for_widget(widget:QWidget, content_widget:QWidget)->QRect|None:
    try:
        if widget is None or not widget.isVisible():
            return None
        top_left=widget.mapTo(content_widget, QPoint(0,0))
        r=QRect(top_left.x(), top_left.y(), widget.width(), widget.height())
        r=r.intersected(QRect(0,0,content_widget.width(),content_widget.height()))
        if r.width()<8 or r.height()<8:
            return None
        return r
    except Exception:
        return None

def region_from_feed(feed:QWidget, content_widget:QWidget, slot:int, role:str)->VideoRegion|None:
    r=rect_for_widget(feed, content_widget)
    if r is None:
        return None
    inst=int(getattr(feed,"installment_idx",0))
    is_night=bool(getattr(feed,"is_night",False))
    return VideoRegion(
        slot=int(slot), stream_id=stream_id_for(inst,is_night),
        installment=inst, is_night=is_night, label=safe_label(feed,inst,is_night),
        x=int(r.x()), y=int(r.y()), w=int(r.width()), h=int(r.height()),
        z=10+int(slot), mode_role=role, visible=True
    )

def snapshot_payload(mode:str, layout:str, regions:list[VideoRegion], settings_visible:bool=False)->dict:
    exported_regions = [] if settings_visible else [asdict(r) for r in regions]
    return {
        "type":"layout.snapshot","schema_version":1,"timestamp_ms":int(time.time()*1000),
        "mode":mode,"layout":layout,"content_rect":{"x":0,"y":0,"w":SCREEN_W,"h":CONTENT_H},
        "video_regions":exported_regions,
        "non_video_regions":[{"name":"bottom_bar","x":0,"y":CONTENT_H,"w":SCREEN_W,"h":BAR_H}],
        "settings_visible":bool(settings_visible)
    }

def validate_video_geometry(payload:dict)->list[str]:
    errors:list[str]=[]
    content=payload.get("content_rect") or {}
    cx=int(content.get("x",0)); cy=int(content.get("y",0))
    cw=int(content.get("w",SCREEN_W)); ch=int(content.get("h",CONTENT_H))
    settings_visible=bool(payload.get("settings_visible",False))
    regions=payload.get("video_regions") or []

    if settings_visible and regions:
        errors.append("settings overlay is visible but video regions are still exported")

    for idx,r in enumerate(regions):
        try:
            x=int(r["x"]); y=int(r["y"]); w=int(r["w"]); h=int(r["h"])
        except Exception:
            errors.append(f"region {idx} has invalid geometry")
            continue
        if w <= 0 or h <= 0:
            errors.append(f"region {idx} has non-positive size {w}x{h}")
            continue
        if x < cx or y < cy or x + w > cx + cw or y + h > cy + ch:
            errors.append(f"region {idx} is outside content rect: ({x},{y},{w},{h})")
        if y + h > CONTENT_H:
            errors.append(f"region {idx} overlaps bottom bar: ({x},{y},{w},{h})")

    if payload.get("mode") == "radar":
        center_left=int(SCREEN_W * 0.24)
        center_right=int(SCREEN_W * 0.76)
        for idx,r in enumerate(regions):
            role=str(r.get("mode_role",""))
            x=int(r.get("x",0)); w=int(r.get("w",0))
            crosses_center = x < center_right and x + w > center_left
            if role != "mode2_side_camera" or crosses_center:
                errors.append(f"radar mode exported non-side-camera region {idx}: role={role} x={x} w={w}")

    return errors

def write_snapshot(payload:dict, path:Path=SNAPSHOT_PATH)->None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

class GeometryDebugOverlay(QWidget):
    def __init__(self,parent=None):
        super().__init__(parent)
        self.payload={}
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setStyleSheet("background:transparent;")
    def set_payload(self,payload:dict):
        self.payload=payload or {}
        self.update()
    def paintEvent(self,_ev):
        p=QPainter(self); p.setRenderHint(QPainter.RenderHint.Antialiasing)
        regions=self.payload.get("video_regions") or []
        p.setFont(QFont("Monospace",9,QFont.Weight.Bold))
        p.setPen(QPen(QColor(TEAL),1))
        p.drawText(10,18,f"REAL UI GEOMETRY DEBUG: {self.payload.get('mode','?')} / {self.payload.get('layout','?')} / regions={len(regions)}")
        colors=[TEAL,AMBER,PURPLE,GREEN,RED]
        for idx,r in enumerate(regions):
            col=QColor(colors[idx%len(colors)])
            x,y,w,h=int(r["x"]),int(r["y"]),int(r["w"]),int(r["h"])
            p.setPen(QPen(col,3)); p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(x,y,max(1,w-1),max(1,h-1))
            label=f'{r.get("slot")} | s{r.get("stream_id")} | {r.get("label")}'
            p.fillRect(x+4,y+4,min(max(120,len(label)*8),max(120,w-8)),18,QColor(0,0,0,210))
            p.setPen(col); p.drawText(x+8,y+17,label)
        if not regions:
            p.setPen(QPen(QColor(RED),2)); p.setFont(QFont("Monospace",13,QFont.Weight.Bold))
            p.drawText(24,56,"NO VIDEO REGIONS EXPORTED — DO NOT CONNECT LIVE VIDEO")
        p.end()
