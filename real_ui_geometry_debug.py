#!/usr/bin/env python
from __future__ import annotations
import argparse, logging, os, sys
from pathlib import Path
from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import QApplication

ROOT=Path(__file__).resolve().parent
TACTICAL_UI_DIR=ROOT/"tactical_ui"
sys.path.insert(0,str(TACTICAL_UI_DIR))

from tactical_ui import TacticalUI  # type: ignore
from geometry_contract_runtime import GeometryDebugOverlay, region_from_feed, snapshot_payload, validate_video_geometry, write_snapshot, CONTENT_H, SCREEN_W

def extract_mode1(ui)->list:
    regions=[]; m=ui._mode1
    if getattr(m,"_expanded",-1)>=0 and getattr(m,"_expanded_tile",None) is not None:
        r=region_from_feed(m._expanded_tile, ui._content, 0, "mode1_focus")
        if r: r.z=50; regions.append(r)
        return regions
    for idx,slot in enumerate(getattr(m,"_slots",[]) or []):
        r=region_from_feed(getattr(slot,"feed",None), ui._content, idx, "mode1_grid")
        if r: regions.append(r)
    return regions

def extract_mode2(ui)->list:
    regions=[]; m=ui._mode2
    for idx,slot in enumerate(getattr(m,"_slots",[]) or []):
        r=region_from_feed(getattr(slot,"feed",None), ui._content, idx, "mode2_side_camera")
        if r: regions.append(r)
    return regions

def extract_mode3(ui)->list:
    regions=[]; m=ui._mode3; state=getattr(m,"_state",0)
    if state==0:
        tiles=m._wgrid.property("tiles") or []; role="mode3_grid"
    elif state==1:
        tile=m._wsingle.property("tile"); tiles=[tile] if tile else []; role="mode3_single_alert"
    elif state==2:
        tiles=m._wsplit.property("tiles") or []; role="mode3_split_alert"
    else:
        tiles=m._wquad.property("tiles") or []; role="mode3_quad_alert"
    for idx,feed in enumerate(tiles):
        r=region_from_feed(feed, ui._content, idx, role)
        if r: regions.append(r)
    return regions

def mode_name(ui)->str:
    cur=getattr(ui,"_cur_mode",1)
    return "grid" if cur==1 else "radar" if cur==2 else "auto"

def extract_regions(ui)->list:
    cur=getattr(ui,"_cur_mode",1)
    if cur==1: return extract_mode1(ui)
    if cur==2: return extract_mode2(ui)
    return extract_mode3(ui)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--zmq-host", default="127.0.0.1")
    parser.add_argument("--zmq-port", type=int, default=5557)
    parser.add_argument("--log-level", default="INFO")
    args=parser.parse_args()
    logging.basicConfig(level=getattr(logging,args.log_level.upper(),logging.INFO),
                        format="%(asctime)s %(levelname)-8s %(name)-16s %(message)s")
    os.environ["RADARS_VIDEO_ABOVE_UI"]="0"
    app=QApplication(sys.argv)
    ui=TacticalUI(zmq_host=args.zmq_host, zmq_port=args.zmq_port, fullscreen=False, production_video=False)
    overlay=GeometryDebugOverlay(ui._content)
    overlay.setGeometry(0,0,SCREEN_W,CONTENT_H)
    overlay.raise_(); overlay.show()
    def update_snapshot():
        try:
            payload=snapshot_payload(
                mode=mode_name(ui),
                layout=getattr(ui._model,"camera_layout",""),
                regions=extract_regions(ui),
                settings_visible=bool(ui._settings.isVisible())
            )
            errors=validate_video_geometry(payload)
            if errors:
                logging.getLogger("geometry").warning("snapshot validation failed: %s", "; ".join(errors))
            write_snapshot(payload)
            overlay.set_payload(payload)
            overlay.raise_()
            if ui._settings.isVisible():
                ui._settings.raise_()
        except Exception as e:
            logging.getLogger("geometry").exception("snapshot update failed: %s", e)
    timer=QTimer(); timer.timeout.connect(update_snapshot); timer.start(250)
    QTimer.singleShot(100, update_snapshot); QTimer.singleShot(500, update_snapshot)
    QShortcut(QKeySequence("D"), ui).activated.connect(update_snapshot)
    sys.exit(app.exec())

if __name__=="__main__":
    main()
