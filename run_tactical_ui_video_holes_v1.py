#!/usr/bin/env python
from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import gi
gi.require_version("Gst", "1.0")
from gi.repository import Gst
import yaml

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parent
TACTICAL_UI_DIR = ROOT / "tactical_ui"
sys.path.insert(0, str(TACTICAL_UI_DIR))
sys.path.insert(0, str(ROOT))

from tactical_ui import TacticalUI  # type: ignore
from geometry_contract_runtime import snapshot_payload, validate_video_geometry, write_snapshot
from real_ui_geometry_debug import extract_regions, mode_name
from video_holes.runtime_loader import load_streams
from video_holes.hole_pool import VideoHolePool


def _render_mode(runtime_path: str) -> str:
    try:
        data = yaml.safe_load(Path(runtime_path).read_text(encoding="utf-8")) or {}
    except Exception:
        return "deepstream"
    video_holes = data.get("video_holes") or {}
    if not isinstance(video_holes, dict):
        return "deepstream"
    return str(video_holes.get("render_mode", "deepstream")).lower()


def _ui_zmq_endpoint(runtime_path: str) -> tuple[str, int]:
    try:
        data = yaml.safe_load(Path(runtime_path).read_text(encoding="utf-8")) or {}
    except Exception:
        return "127.0.0.1", 5557
    endpoints = data.get("endpoints") or {}
    if not isinstance(endpoints, dict):
        return "127.0.0.1", 5557
    telemetry = endpoints.get("ui_telemetry_pub") or {}
    if not isinstance(telemetry, dict):
        return "127.0.0.1", 5557
    connect = str(telemetry.get("connect") or "tcp://127.0.0.1:5557")
    parsed = urlparse(connect)
    return parsed.hostname or "127.0.0.1", int(parsed.port or 5557)


def main():
    parser = argparse.ArgumentParser(description="Run real tactical UI with direct native video holes V1")
    parser.add_argument("--runtime", default="runtime.yaml")
    parser.add_argument("--max-holes", type=int, default=8)
    parser.add_argument("--start-sim", action="store_true", help="start local metadata sim on :5557 for radar/alerts/video health")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-8s %(name)-16s %(message)s",
    )

    # Important: do not create the old giant production video host.
    os.environ["RADARS_VIDEO_ABOVE_UI"] = "0"
    os.environ["RADARS_VIDEO_HOLES"] = "1"

    sim_proc = None
    if args.start_sim:
        sim_host, sim_port = _ui_zmq_endpoint(args.runtime)
        sim_proc = subprocess.Popen([
            sys.executable,
            str(ROOT / "production" / "sim" / "sim_server.py"),
            "--endpoint",
            f"tcp://{sim_host}:{sim_port}",
            "--log-level",
            args.log_level,
        ])

    Gst.init(None)
    app = QApplication(sys.argv)

    zmq_host, zmq_port = _ui_zmq_endpoint(args.runtime)
    ui = TacticalUI(
        fullscreen=False,
        production_video=False,
        runtime_path=args.runtime,
        zmq_host=zmq_host,
        zmq_port=zmq_port,
    )
    streams = load_streams(args.runtime)
    render_mode = _render_mode(args.runtime)
    logging.getLogger("video_holes").info("render_mode=%s", render_mode)
    pool = VideoHolePool(ui._content, streams, max_holes=args.max_holes, render_mode=render_mode)
    ui._bridge.video_health_updated.connect(pool.update_stream_health)
    last_snapshot_sig = {"value": None}
    last_active_sig = {"value": None, "sent_at": 0.0}
    last_settings_visible = {"value": False}
    regions_suppressed = {"value": False}

    def hide_video_holes_for_settings():
        regions_suppressed["value"] = True
        last_settings_visible["value"] = True
        pool.hide_holes()
        ui._settings.raise_()

    def update_video_regions():
        try:
            settings_visible = bool(ui._settings.isVisible())
            regions_obj = extract_regions(ui)
            payload = snapshot_payload(
                mode=mode_name(ui),
                layout=getattr(ui._model, "camera_layout", ""),
                regions=regions_obj,
                settings_visible=settings_visible,
            )
            validation_errors = validate_video_geometry(payload)
            if validation_errors:
                logging.getLogger("video_holes").warning(
                    "geometry validation failed: %s", "; ".join(validation_errors)
                )
                if not settings_visible:
                    pool.hide_holes()
                    return
            write_snapshot(payload)

            regions = payload.get("video_regions") or []
            sig = json.dumps({
                "regions": regions,
                "settings_visible": payload.get("settings_visible", False),
            }, sort_keys=True, separators=(",", ":"))
            changed = sig != last_snapshot_sig["value"]
            if sig != last_snapshot_sig["value"]:
                last_snapshot_sig["value"] = sig

            # If settings is open, keep it above holes.
            # Otherwise keep holes visible on top of camera tile backgrounds.
            if settings_visible:
                pool.hide_holes()
                regions_suppressed["value"] = True
                ui._settings.raise_()
            else:
                if changed or regions_suppressed["value"]:
                    pool.apply_regions(regions)
                if last_settings_visible["value"] or regions_suppressed["value"]:
                    changed = True
                    regions_suppressed["value"] = False
                if changed:
                    pool.raise_holes()
                    ui.raise_mode_surfaces()
                elif mode_name(ui) == "radar":
                    ui.raise_mode_surfaces()
                targets = sorted(
                    pool.active_display_targets(),
                    key=lambda item: int(item.get("slot", 0)),
                )
                active_sig = json.dumps(targets, sort_keys=True, separators=(",", ":"))
                now = time.monotonic()
                if active_sig != last_active_sig["value"] or (now - float(last_active_sig["sent_at"])) >= 2.0:
                    last_active_sig["value"] = active_sig
                    last_active_sig["sent_at"] = now
                    ui._publish_cmd(
                        json.dumps(
                            {
                                "cmd": "video_active_streams",
                                "stream_ids": [int(item["stream_id"]) for item in targets],
                                "windows": targets if render_mode == "deepstream" else [],
                            }
                        )
                    )
            last_settings_visible["value"] = settings_visible

            # Bottom bar is outside content area, not affected.
        except Exception as e:
            logging.getLogger("video_holes").exception("update failed: %s", e)

    timer = QTimer()
    timer.timeout.connect(update_video_regions)
    timer.start(300)

    QTimer.singleShot(250, update_video_regions)
    QTimer.singleShot(1000, update_video_regions)
    ui._settings.opened.connect(hide_video_holes_for_settings)
    ui._settings.closed.connect(update_video_regions)

    def cleanup():
        pool.stop_all()
        if sim_proc is not None and sim_proc.poll() is None:
            sim_proc.terminate()
        app.quit()

    signal.signal(signal.SIGINT, lambda *_: cleanup())
    ui.destroyed.connect(lambda *_: pool.stop_all())

    rc = app.exec()
    pool.stop_all()
    if sim_proc is not None and sim_proc.poll() is None:
        sim_proc.terminate()
        try:
            sim_proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            sim_proc.kill()
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
