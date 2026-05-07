"""Mode 2 radar scope with surrounding sectors and target distance callouts."""
from __future__ import annotations
import math
from PyQt6.QtCore import Qt, QRectF, QPointF, QTimer
from PyQt6.QtWidgets import QWidget
from PyQt6.QtGui import (QPainter, QColor, QPen, QBrush, QFont, QPainterPath, QRadialGradient)
from style.theme import *
from pipeline.state_model import UIStateModel

MAX_R=50.0
INNER_COVER_R=27.0
NO_DETECT_WIDTH_DEG=12.0
INNER_BLIND_WIDTH_DEG=15.0

SECTOR_CENTERS=[
    120.0, 160.0, 20.0, 60.0,
    200.0, 240.0, 300.0, 340.0,
]
OUTER_PANEL_WIDTH_DEG=54.0
SECTOR_LABEL_R=53.5
NO_DETECT_AXES=[0.0,90.0,180.0,270.0]


class RadarOverlay(QWidget):
    def __init__(self,model:UIStateModel,parent=None):
        super().__init__(parent)
        self._model=model; self._sweep=0.0
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, False)
        self.setAutoFillBackground(False)
        self.setStyleSheet(f"background:#02070D;border-left:1px solid {BORDER};border-right:1px solid {BORDER};")
        QTimer(self,timeout=self._tick,interval=120).start()

    @property
    def _cfg(self):
        return getattr(self._model, "radar_scope_config", None)

    def reload_config(self):
        self.update()

    def _tick(self):
        if self._model.motion_state=="PARKED": self._sweep=(self._sweep+1.2)%360.0
        self.update()

    def _max_range(self): return float(getattr(self._cfg, "max_range_m", MAX_R))
    def _s(self): return min(self.width(),self.height())*0.44/max(1.0,self._max_range())
    def _cx(self): return self.width()/2
    def _cy(self): return self.height()/2
    def _px(self,x,y): return self._cx()+x*self._s(), self._cy()-y*self._s()
    def _polar_px(self,angle_deg:float,range_m:float):
        a=math.radians(angle_deg)
        r=min(self._max_range(),max(0.0,range_m))*self._s()
        return self._cx()+math.cos(a)*r, self._cy()-math.sin(a)*r

    def paintEvent(self,_ev):
        p=QPainter(self); p.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._background(p)
        self._grid(p); self._sectors(p); self._vehicle(p)
        if self._model.motion_state=="PARKED": self._tracks(p)
        else: self._suspended(p)
        self._legend(p)
        p.end()

    def _background(self,p):
        p.fillRect(self.rect(),QColor("#02070D"))
        cx,cy=self._cx(),self._cy()
        grad=QRadialGradient(QPointF(cx,cy),min(self.width(),self.height())*0.52)
        grad.setColorAt(0.0,QColor("#071522"))
        grad.setColorAt(0.62,QColor("#04101A"))
        grad.setColorAt(1.0,QColor("#02070D"))
        p.fillRect(self.rect(),QBrush(grad))

    def _grid(self,p):
        cx,cy,s=self._cx(),self._cy(),self._s()
        max_r=self._max_range()
        step=max(5.0,max_r/5.0)
        rings=[round(step*i,1) for i in range(1,6)]
        for idx,rm in enumerate(rings,1):
            rp=rm*s
            outer=abs(rm-max_r)<0.01
            ring=QColor("#25536E" if outer else "#173C55")
            ring.setAlpha(155 if outer else 100)
            p.setPen(QPen(ring,1.6 if outer else 1.0)); p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(cx,cy),rp,rp)
            if idx in (3,5) or outer:
                p.setPen(QPen(QColor(TEXT_DIM),1)); p.setFont(QFont(FONT_MONO,FONT_TINY))
                p.drawText(int(cx+5),int(cy-rp-3),f"{rm:g}m")
        axis=QColor("#1F4C66"); axis.setAlpha(115)
        p.setPen(QPen(axis,1.0))
        p.drawLine(int(cx),int(cy-max_r*s),int(cx),int(cy+max_r*s))
        p.drawLine(int(cx-max_r*s),int(cy),int(cx+max_r*s),int(cy))

    def _wedge_path(self,radius_px:float,center_deg:float,fov_deg:float):
        cx,cy=self._cx(),self._cy()
        rect=QRectF(cx-radius_px,cy-radius_px,radius_px*2,radius_px*2)
        path=QPainterPath()
        path.moveTo(cx,cy)
        path.arcTo(rect,center_deg+fov_deg/2.0,-fov_deg)
        path.closeSubpath()
        return path

    def _annular_wedge_path(self,inner_px:float,outer_px:float,center_deg:float,fov_deg:float):
        cx,cy=self._cx(),self._cy()
        outer=QRectF(cx-outer_px,cy-outer_px,outer_px*2,outer_px*2)
        inner=QRectF(cx-inner_px,cy-inner_px,inner_px*2,inner_px*2)
        path=QPainterPath()
        path.arcMoveTo(outer,center_deg+fov_deg/2.0)
        path.arcTo(outer,center_deg+fov_deg/2.0,-fov_deg)
        path.arcTo(inner,center_deg-fov_deg/2.0,fov_deg)
        path.closeSubpath()
        return path

    def _ray_endpoint(self,angle_deg:float,range_m:float):
        return self._polar_px(angle_deg,range_m)

    def _draw_ray(self,p,angle_deg:float,range_m:float,col:QColor,width:float=1.0,style=Qt.PenStyle.SolidLine):
        cx,cy=self._cx(),self._cy()
        x,y=self._ray_endpoint(angle_deg,range_m)
        p.setPen(QPen(col,width,style))
        p.drawLine(int(cx),int(cy),int(x),int(y))

    def _draw_fov_layer(self,p,center:float,radius_px:float,fov:float,col:QColor,alpha:int,width:float,style=Qt.PenStyle.SolidLine):
        path=self._wedge_path(radius_px,center,fov)
        line=QColor(col); line.setAlpha(alpha)
        p.setPen(QPen(line,width,style))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        return path

    def _sectors(self,p):
        cfg=self._cfg
        s=self._s()
        max_range=self._max_range()
        inner_m=float(getattr(cfg,"inner_coverage_radius_m",INNER_COVER_R))
        radar_fov=float(getattr(cfg,"radar_fov_deg",RADAR_FOV_DEG))
        day_fov=float(getattr(cfg,"day_fov_deg",DAY_CAM_FOV_DEG))
        ir_fov=float(getattr(cfg,"ir_fov_deg",IR_CAM_FOV_DEG))
        outer_panel_width=float(getattr(cfg,"outer_panel_width_deg",OUTER_PANEL_WIDTH_DEG))
        centers=tuple(getattr(cfg,"sector_centers_deg",SECTOR_CENTERS))
        labels=tuple(getattr(cfg,"sector_labels",INST_NAMES))
        colors=tuple(getattr(cfg,"colors_by_corner",CORNER_COLORS))
        no_detect_axes=tuple(getattr(cfg,"no_detect_axes_deg",NO_DETECT_AXES))
        no_detect_width=float(getattr(cfg,"no_detect_width_deg",NO_DETECT_WIDTH_DEG))
        inner_blind_width=float(getattr(cfg,"inner_blind_width_deg",INNER_BLIND_WIDTH_DEG))
        label_r=float(getattr(cfg,"sector_label_radius_m",SECTOR_LABEL_R))
        radar_r=max_range*s
        inner_r=inner_m*s
        day_r=max_range*s*0.88
        ir_r=max_range*s*0.76

        # Outer physical radar coverage panels. These are intentionally drawn
        # as a panel ring so blind corridors remain visually obvious.
        for inst,center in enumerate(centers):
            enabled=self._model.installment_enabled[inst]
            col=QColor(colors[inst//2])
            if enabled:
                panel=QColor(getattr(cfg,"panel_color","#1C6DFF"))
                panel.setAlpha(62)
                p.fillPath(self._annular_wedge_path(inner_r,radar_r,center,outer_panel_width),panel)
                edge=QColor(col); edge.setAlpha(220)
                p.setPen(QPen(edge,1.6))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPath(self._annular_wedge_path(inner_r,radar_r,center,outer_panel_width))
            else:
                off=QColor(TEXT_DIM); off.setAlpha(26)
                p.setPen(QPen(off,0.9,Qt.PenStyle.DashLine))
                p.drawPath(self._annular_wedge_path(inner_r,radar_r,center,outer_panel_width))

        # Inner overlap/near-field area. It is not "empty": it is the shared
        # vehicle zone where detections may be ambiguous near blocked axes.
        cx,cy=self._cx(),self._cy()
        inner_fill=QColor(getattr(cfg,"inner_color","#7A4CFF")); inner_fill.setAlpha(38)
        inner_edge=QColor(AMBER); inner_edge.setAlpha(175)
        p.setPen(QPen(inner_edge,1.4))
        p.setBrush(QBrush(inner_fill))
        p.drawEllipse(QPointF(cx,cy),inner_r,inner_r)

        # Hard no-detect / low-confidence corridors caused by the vehicle axes.
        for axis in no_detect_axes:
            outer_gap=QColor("#02070D"); outer_gap.setAlpha(238)
            p.fillPath(self._wedge_path(radar_r*1.03,axis,no_detect_width),outer_gap)
            inner_gap=QColor(getattr(cfg,"blind_color","#821D2D")); inner_gap.setAlpha(95)
            p.fillPath(self._wedge_path(inner_r*1.05,axis,inner_blind_width),inner_gap)
            gap_edge=QColor(AMBER); gap_edge.setAlpha(135)
            for sign in (-1,1):
                self._draw_ray(p,axis+sign*no_detect_width/2.0,max_range,gap_edge,0.8,Qt.PenStyle.DashLine)
            axis_line=QColor(AMBER); axis_line.setAlpha(85)
            self._draw_ray(p,axis,max_range,axis_line,0.8,Qt.PenStyle.DashLine)

        # FOV cross-sections on top of the physical panels: radar/day/IR.
        for inst,center in enumerate(centers):
            enabled=self._model.installment_enabled[inst]
            col=QColor(colors[inst//2])
            if enabled:
                self._draw_fov_layer(p,center,radar_r,radar_fov,col,190,1.25)
                self._draw_fov_layer(p,center,day_r,day_fov,QColor("#3AA9FF"),120,0.9)
                ir_col=QColor(PURPLE if inst%2 else "#CC5CFF")
                self._draw_fov_layer(p,center,ir_r,ir_fov,ir_col,130,0.8,Qt.PenStyle.DashLine)
                center_line=QColor("#4DD8FF" if inst%2==0 else "#FF6FAE")
                center_line.setAlpha(150)
                self._draw_ray(p,center,max_range*0.95,center_line,1.0)

            lx,ly=self._polar_px(center,label_r)
            p.setFont(QFont(FONT_MONO,FONT_SMALL,QFont.Weight.Bold))
            label_col=QColor(col); label_col.setAlpha(230 if enabled else 70)
            p.setPen(QPen(label_col,1))
            label=labels[inst]
            p.drawText(QRectF(lx-28,ly-8,56,16),Qt.AlignmentFlag.AlignCenter,label)

        p.setFont(QFont(FONT_MONO,FONT_TINY,QFont.Weight.Bold))
        nd_col=QColor(RED); nd_col.setAlpha(150)
        p.setPen(QPen(nd_col,1))
        for axis in no_detect_axes:
            lx,ly=self._polar_px(axis,inner_m*0.63)
            p.drawText(QRectF(lx-24,ly-7,48,14),Qt.AlignmentFlag.AlignCenter,"BLIND")

        if self._model.motion_state=="PARKED":
            cx,cy=self._cx(),self._cy()
            angle=self._sweep
            sx,sy=self._polar_px(angle,max_range)
            sweep=QColor(TEAL); sweep.setAlpha(130)
            p.setPen(QPen(sweep,1.2)); p.drawLine(int(cx),int(cy),int(sx),int(sy))

    def _vehicle(self,p):
        s=self._s(); cx,cy=self._cx(),self._cy()
        vw,vh=VEH_W*s,VEH_H*s
        body=QRectF(cx-vw/2,cy-vh/2,vw,vh)
        p.setPen(QPen(QColor(TEAL),1.5)); p.setBrush(QBrush(QColor("#0A1C2C")))
        p.drawRoundedRect(body,3,3)
        ws=QRectF(cx-vw*0.35,cy-vh*0.5+vh*0.05,vw*0.7,vh*0.13)
        p.setBrush(QBrush(QColor("#08202E"))); p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(ws,2,2)
        p.setBrush(QBrush(QColor(TEAL))); p.setPen(Qt.PenStyle.NoPen)
        arrow=QPainterPath(); ty=cy-vh/2-9
        arrow.moveTo(cx,ty); arrow.lineTo(cx-4,ty+7); arrow.lineTo(cx+4,ty+7)
        arrow.closeSubpath(); p.drawPath(arrow)

    def _track_position(self,t):
        cfg=self._cfg
        centers=tuple(getattr(cfg,"sector_centers_deg",SECTOR_CENTERS))
        max_range=self._max_range()
        x=float(getattr(t,"x_m",0.0) or 0.0)
        y=float(getattr(t,"y_m",0.0) or 0.0)
        rng=float(getattr(t,"range_m",0.0) or 0.0)
        if abs(x)>0.05 or abs(y)>0.05:
            mag=math.sqrt(x*x+y*y)
            if mag > max_range and mag > 0:
                x=x/mag*max_range; y=y/mag*max_range
            return self._px(x,y)
        return self._polar_px(centers[int(getattr(t,"installment",0))%len(centers)],rng)

    def _tracks(self,p):
        for t in self._model.tracks:
            if not self._model.corner_enabled(t.corner):
                continue
            if getattr(t, "hits", 1) < 2:
                continue
            px,py=self._track_position(t)
            colors=tuple(getattr(self._cfg,"colors_by_corner",CORNER_COLORS))
            col=QColor(sev_color(t.range_m) if t.range_m<25 else colors[t.corner])
            p.setPen(QPen(col,1))
            p.drawLine(int(self._cx()),int(self._cy()),int(px),int(py))
            if t.range_m < 10:
                outer=QColor(col); outer.setAlpha(55)
                p.setPen(QPen(outer,2)); p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(QPointF(px,py),15,15)
            g=QColor(col); g.setAlpha(35)
            p.setPen(Qt.PenStyle.NoPen); p.setBrush(QBrush(g))
            p.drawEllipse(QPointF(px,py),10,10)
            p.setBrush(QBrush(col)); p.drawEllipse(QPointF(px,py),4,4)
            label=f"PERSON {t.range_m:.0f}m"
            src="+".join(x.upper().replace("NIGHT","IR") for x in getattr(t,"sources",[])[:3]) or "RADAR"
            chip_w=max(78, min(126, len(label)*7))
            chip_h=29
            lx=min(max(px+10,4),self.width()-chip_w-4)
            ly=min(max(py-24,4),self.height()-chip_h-4)
            p.fillRect(int(lx), int(ly), chip_w, chip_h, QColor(0,0,0,185))
            p.setPen(QPen(col,1)); p.setFont(QFont(FONT_MONO,FONT_TINY,QFont.Weight.Bold))
            p.drawText(int(lx+5),int(ly+12),label)
            p.setFont(QFont(FONT_MONO,FONT_TINY)); p.setPen(QPen(QColor(TEXT_SEC),1))
            p.drawText(int(lx+5),int(ly+25),src)

    def _legend(self,p):
        """FOV legend bottom-right of radar."""
        cfg=self._cfg
        lx=self.width()-88; ly=self.height()-62
        p.fillRect(lx-4,ly-4,92,60,QColor(0,0,0,160))
        items=[
            (TEAL,      Qt.PenStyle.SolidLine, 1.3, f"Radar {float(getattr(cfg,'radar_fov_deg',RADAR_FOV_DEG)):.0f}°"),
            (TEAL,      Qt.PenStyle.SolidLine, 1.0, f"Day   {float(getattr(cfg,'day_fov_deg',DAY_CAM_FOV_DEG)):.0f}°"),
            (PURPLE,    Qt.PenStyle.DashLine,  0.9, f"IR    {float(getattr(cfg,'ir_fov_deg',IR_CAM_FOV_DEG)):.0f}°"),
        ]
        for i,(col,style,w,txt) in enumerate(items):
            y=ly+i*18
            c=QColor(col); c.setAlpha(160)
            p.setPen(QPen(c,w,style)); p.drawLine(lx,y+5,lx+16,y+5)
            p.setPen(QPen(QColor(TEXT_SEC),1)); p.setFont(QFont(FONT_MONO,FONT_TINY))
            p.drawText(lx+20,y+9,txt)

    def _suspended(self,p):
        p.fillRect(self.rect(),QColor(0,0,0,160))
        col=AMBER if self._model.motion_state=="MOVING" else RED
        p.setPen(QPen(QColor(col),1)); p.setFont(QFont(FONT_MONO,FONT_MED,QFont.Weight.Bold))
        p.drawText(QRectF(0,self._cy()-15,self.width(),25),
                   Qt.AlignmentFlag.AlignCenter,self._model.motion_state)
        p.setFont(QFont(FONT_MONO,FONT_SMALL)); p.setPen(QPen(QColor(TEXT_SEC),1))
        p.drawText(QRectF(0,self._cy()+14,self.width(),18),
                   Qt.AlignmentFlag.AlignCenter,"Detection suspended")

    def mousePressEvent(self,ev):
        cfg=self._cfg
        centers=tuple(getattr(cfg,"sector_centers_deg",SECTOR_CENTERS))
        radar_fov=float(getattr(cfg,"radar_fov_deg",RADAR_FOV_DEG))
        x,y=ev.position().x(),ev.position().y()
        dx=x-self._cx(); dy=y-self._cy()
        if math.sqrt(dx*dx+dy*dy)>self._max_range()*self._s()*1.12:
            super().mousePressEvent(ev); return
        click_ang=math.degrees(math.atan2(-dy,dx))%360.0
        def adiff(a,b): return abs((a-b+180.0)%360.0-180.0)
        inst=min(range(len(centers)),key=lambda i:adiff(click_ang,centers[i]))
        if inst < len(self._model.installment_enabled) and adiff(click_ang,centers[inst]) <= radar_fov/2:
            self._model.set_installment_enabled(inst, not self._model.installment_enabled[inst])
            self.update(); return
        super().mousePressEvent(ev)
