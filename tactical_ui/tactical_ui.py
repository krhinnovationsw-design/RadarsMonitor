#!/usr/bin/env python3
"""
RadarsMonitor Tactical Display v7 — production final.

Layout (1024×768):
  ┌─────────────────────────────┐ 712px  Content (FIXED — never changes)
  │  No global alert banners │        Alerts render in-place
  │  Mode stack                 │
  └─────────────────────────────┘  56px  BottomBar: views+sectors+metrics+motion+clock

No top bar. Clock and PARKED/MOVING are in the bottom bar right side.

Production:
  bind_deepstream_sink(sink) → zero-copy EGL to video_host
  ZMQ PUB on :5558 for UI commands → all sector/layout changes published
"""
from __future__ import annotations
import argparse, json, logging, os, sys
from pathlib import Path
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout,
                              QStackedWidget)
from PyQt6.QtGui import QKeySequence, QShortcut

sys.path.insert(0, os.path.dirname(__file__))
from style.theme import *
from pipeline.zmq_bridge import ZmqBridge
from pipeline.state_model import UIStateModel
from pipeline.installation_config import load_radar_scope_config
from components.bottom_bar import BottomBar
from components.settings_overlay import SettingsOverlay
from modes.mode1_human_loop import Mode1HumanLoop
from modes.mode2_command_center import Mode2CommandCenter
from modes.mode3_full_auto import Mode3FullAuto

logger = logging.getLogger(__name__)

def _make_overlay_transparent(widget) -> None:
    """Make Qt widgets safe to place above the native DeepStream video window.

    This prevents the mode stack / grid containers from painting an opaque
    backing store over the nveglglessink child window.  No video frames are
    copied into Qt; this only controls widget composition.
    """
    try:
        if getattr(widget, "opaque_mode_page", False):
            return
        widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        widget.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        widget.setAutoFillBackground(False)
        widget.setStyleSheet((widget.styleSheet() or "") + ";background:transparent;")
    except Exception:
        pass



class TacticalUI(QMainWindow):
    def __init__(self, zmq_host="127.0.0.1", zmq_port=5557,
                 fullscreen=False, production_video=False, runtime_path: str | None = None):
        super().__init__()
        self.setWindowTitle("RadarsMonitor")
        self.setFixedSize(SCREEN_W, SCREEN_H)
        self.setStyleSheet(qss())

        self._model    = UIStateModel()
        self._model.production_video = production_video
        self._runtime_path = runtime_path or os.environ.get("RADARSMONITOR_RUNTIME") or "runtime.yaml"
        self._runtime_mtime = 0.0
        self._reload_runtime_config(force=True)
        self._cur_mode = 1
        self._zmq_pub  = None

        # ZMQ subscriber
        self._bridge = ZmqBridge(host=zmq_host, pub_port=zmq_port)
        self._bridge.radar_tracks_received.connect(lambda d: self._model.update_from_radar(d))
        self._bridge.detections_received.connect(lambda d: self._model.update_from_detection(d))
        self._bridge.motion_state_changed.connect(self._on_motion)
        self._bridge.health_updated.connect(lambda d: self._model.update_health(d))
        self._bridge.mask_updated.connect(lambda d: self._model.update_mask(d))
        self._bridge.alert_received.connect(lambda d: self._model.update_alert(d))
        self._bridge.command_received.connect(self._handle_external_command)
        self._bridge.start()
        self._init_zmq_pub(zmq_host, zmq_port + 1)

        # ── Root: content area (full height) + bottom bar ────────────────────
        root = QWidget(); root.setStyleSheet(f"background:{BG};")
        self.setCentralWidget(root)
        vbox = QVBoxLayout(root); vbox.setContentsMargins(0,0,0,0); vbox.setSpacing(0)

        # Content area — CONTENT_H, never changes
        self._content = QWidget()
        self._content.setFixedHeight(CONTENT_H)
        self._content.setStyleSheet(f"background:{BG};")
        vbox.addWidget(self._content)

        self._video_holes_mode = os.environ.get("RADARS_VIDEO_HOLES", "0") == "1"

        # video_host — legacy single-surface DeepStream EGL target.
        # In video-hole mode, do not create the old full-content native window.
        # On X11 it can remain as a black child surface above Qt widgets even
        # after hide(), which masks the Mode 2 radar scope.
        self._video_host = QWidget(self._content)
        if self._video_holes_mode:
            self._video_host.setGeometry(0, 0, 1, 1)
            self._video_host.setStyleSheet("background:transparent;")
            self._video_host.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self._video_host.hide()
        else:
            self._video_host.setGeometry(0, 0, SCREEN_W, CONTENT_H)
            self._video_host.setStyleSheet("background:black;")
            self._video_host.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
            self._video_host.setAutoFillBackground(False)

        # Mode stack — transparent, on top of video
        self._stack = QStackedWidget(self._content)
        self._stack.setGeometry(0, 0, SCREEN_W, CONTENT_H)
        self._stack.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._stack.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self._stack.setAutoFillBackground(False)
        self._stack.setStyleSheet("background:transparent;")

        self._mode1 = Mode1HumanLoop(self._model)
        self._mode2 = Mode2CommandCenter(self._model)
        self._mode3 = Mode3FullAuto(self._model)
        for m in [self._mode1, self._mode2, self._mode3]:
            _make_overlay_transparent(m)
            self._stack.addWidget(m)
        self._stack.setCurrentIndex(0)
        self._mode2.hide_radar_surface()
        self._mode1.tile_changed.connect(self._on_tile_changed)
        self._mode2.zmq_command.connect(self._publish_cmd)

        # Settings overlay — slides up over content
        self._settings = SettingsOverlay(self._model, self._content)
        self._settings.setGeometry(0, 0, SCREEN_W, CONTENT_H)
        self._settings.layout_changed.connect(self._on_layout)
        self._settings.zmq_command.connect(self._publish_cmd)
        self._settings.closed.connect(self._sync_video_layering)
        self._video_above_ui = production_video and os.environ.get("RADARS_VIDEO_ABOVE_UI", "0") == "1"

        # Bottom bar — 56px
        self._bar = BottomBar(self._model)
        self._bar.mode_selected.connect(self._set_mode)
        self._bar.settings_opened.connect(self._open_settings_overlay)
        self._bar.zmq_command.connect(self._publish_cmd)
        vbox.addWidget(self._bar)

        # 20 Hz refresh
        QTimer(self, timeout=self._refresh, interval=50).start()
        QTimer(self, timeout=self._model.clear_stale, interval=2000).start()
        QTimer(self, timeout=self._reload_runtime_config, interval=2000).start()

        # Dev shortcuts
        for key,mode in [("1",1),("2",2),("3",3)]:
            QShortcut(QKeySequence(key), self).activated.connect(lambda m=mode: self._set_mode(m))
        QShortcut(QKeySequence("F"), self).activated.connect(
            lambda: self.showNormal() if self.isFullScreen() else self.showFullScreen())
        QShortcut(QKeySequence("Q"), self).activated.connect(self.close)
        QShortcut(QKeySequence("Escape"), self).activated.connect(self._settings.close_overlay)

        if fullscreen: self.showFullScreen()
        else:          self.show()

        # Publish the native video host window id for the DeepStream zero-copy
        # process. The DeepStream wrapper waits for this file and binds
        # nveglglessink to this exact native window. No video frames are copied
        # through Qt/Python.
        QTimer.singleShot(100, self._sync_video_layering)
        QTimer.singleShot(300, self._publish_video_window_id)
        logger.info(f"TacticalUI | {zmq_host}:{zmq_port} | production_video={production_video} | video_above_ui={self._video_above_ui}")



    def _open_settings_overlay(self) -> None:
        self._settings.open_overlay()
        self._settings.raise_()

    def _reload_runtime_config(self, force: bool = False) -> None:
        try:
            path = Path(self._runtime_path)
            mtime = path.stat().st_mtime if path.exists() else 0.0
            if not force and mtime == self._runtime_mtime:
                return
            self._runtime_mtime = mtime
            self._model.radar_scope_config = load_radar_scope_config(path)
            if hasattr(self, "_mode2"):
                self._mode2.update_radar_scope()
            logger.info("Loaded radar scope config from %s", self._model.radar_scope_config.source)
        except Exception as e:
            logger.warning("Could not reload runtime config %s: %s", self._runtime_path, e)

    def _sync_video_layering(self) -> None:
        """Keep native DeepStream video visible on Jetson/X11.

        X11 native child windows do not reliably show through transparent Qt
        siblings.  By default in production we raise the video host above the
        content stack so the operator always sees the real DeepStream output.
        Bottom bar/settings still work; set RADARS_VIDEO_ABOVE_UI=0 to restore
        experimental Qt overlay-on-video composition.
        """
        try:
            if getattr(self, "_video_holes_mode", False):
                self._video_host.hide()
                self._stack.raise_()
                self._settings.raise_()
                return
            if getattr(self, "_video_above_ui", False):
                self._video_host.raise_()
                self._settings.raise_()
                if not self._settings.isVisible():
                    self._video_host.raise_()
            else:
                self._video_host.lower()
                self._stack.raise_()
                self._settings.raise_()
        except Exception as e:
            logger.debug("video layering sync failed: %s", e)

    # ── ZMQ publisher ─────────────────────────────────────────────────────────
    def _init_zmq_pub(self, host:str, port:int):
        try:
            import zmq; ctx=zmq.Context()
            self._zmq_pub=ctx.socket(zmq.PUB)
            self._zmq_pub.connect(f"tcp://{host}:{port}")
            logger.info(f"ZMQ CMD PUB connected to tcp://{host}:{port}")
        except Exception as e:
            logger.warning(f"ZMQ CMD PUB unavailable: {e}"); self._zmq_pub=None

    def _publish_cmd(self, json_str:str):
        logger.info(f"UI→ZMQ: {json_str}")
        if self._zmq_pub:
            try: self._zmq_pub.send_multipart([b"cmd/control", json_str.encode()])
            except Exception as e: logger.error(f"ZMQ publish: {e}")

    # ── Production API ────────────────────────────────────────────────────────
    def video_host_win_id(self) -> int: return int(self._video_host.winId())

    def _publish_video_window_id(self) -> None:
        if getattr(self, "_video_holes_mode", False):
            return
        try:
            from pathlib import Path
            path = Path(os.environ.get("RADARSMONITOR_VIDEO_WINID_FILE", "/tmp/radarsmonitor/video_host_win_id.txt"))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(str(self.video_host_win_id()), encoding="utf-8")
            logger.info("Published video_host winId=%s to %s", self.video_host_win_id(), path)
        except Exception as e:
            logger.warning("Could not publish video_host window id: %s", e)

    def bind_deepstream_sink(self, sink) -> None:
        try:
            import gi; gi.require_version("GstVideo","1.0")
            from gi.repository import GstVideo
            GstVideo.VideoOverlay.set_window_handle(sink, self.video_host_win_id())
            logger.info(f"DeepStream bound → winId {self.video_host_win_id()}")
        except Exception as e: logger.error(f"bind_deepstream_sink: {e}")

    # ── Handlers ─────────────────────────────────────────────────────────────
    def _on_motion(self, state:str):
        self._model.motion_state = state
        self._bar.set_motion(state)
        if state != "PARKED":
            self._model.reset_detection_state()
            self._mode1.rebuild()
            self._mode1.collapse()
            self._set_mode(1)

    def _on_layout(self, _key:str): self._mode1.rebuild()

    def _handle_external_command(self, data:dict):
        self._model.handle_command(data)
        cmd = str(data.get("cmd", ""))
        if cmd in ("set_layout", "set_tile"):
            self._mode1.rebuild()
            self._mode1.collapse()
            self._sync_video_layering()

    def _on_tile_changed(self, slot:int, inst:int, is_night:bool):
        self._publish_cmd(json.dumps({"cmd":"set_tile","slot":slot,"installment":inst,"is_night":is_night}))

    def _set_mode(self, mode:int):
        if mode != 2:
            self._mode2.hide_radar_surface()
        self._cur_mode=mode; self._stack.setCurrentIndex(mode-1)
        self._sync_video_layering(); self._bar.set_mode(mode)
        self.raise_mode_surfaces()
        self._content.update()
        self._stack.currentWidget().update()
        QTimer.singleShot(0, self._content.update)

    def raise_mode_surfaces(self) -> None:
        try:
            if self._cur_mode == 2:
                self._mode2.raise_radar_surface()
        except Exception as e:
            logger.debug("raise mode surfaces failed: %s", e)

    # ── 20 Hz ─────────────────────────────────────────────────────────────────
    def _refresh(self):
        m=self._model

        # Alerts are rendered only in-place: camera bounding boxes and radar tracks.

        if self._cur_mode==1:   self._mode1.refresh()
        elif self._cur_mode==2: self._mode2.refresh()
        else:                   self._mode3.refresh()
        self._bar.refresh(m)
        if self._settings.isVisible():
            self._settings.sync_dynamic_state()

    def closeEvent(self,ev):
        self._bridge.stop(); self._bridge.wait(2000); ev.accept()


def main():
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)-8s %(name)-16s %(message)s")
    p=argparse.ArgumentParser(description="RadarsMonitor v7")
    p.add_argument("--zmq-host",   default="127.0.0.1")
    p.add_argument("--zmq-port",   type=int, default=5557)
    p.add_argument("--fullscreen", action="store_true")
    p.add_argument("--production-video", action="store_true", help="Overlay UI on DeepStream EGL video_host")
    p.add_argument("--runtime", default=os.environ.get("RADARSMONITOR_RUNTIME", "runtime.yaml"))
    p.add_argument("--log-level",  default="INFO",
                   choices=["DEBUG","INFO","WARNING","ERROR"])
    args=p.parse_args()
    logging.getLogger().setLevel(args.log_level)
    if os.environ.get("QT_QPA_PLATFORM","")=="eglfs":
        os.environ.setdefault("QT_QPA_EGLFS_PHYSICAL_WIDTH","304")
        os.environ.setdefault("QT_QPA_EGLFS_PHYSICAL_HEIGHT","228")
    app=QApplication(sys.argv); app.setApplicationName("RadarsMonitor")
    _w=TacticalUI(zmq_host=args.zmq_host,zmq_port=args.zmq_port,
                  fullscreen=args.fullscreen,production_video=args.production_video,
                  runtime_path=args.runtime)
    sys.exit(app.exec())

if __name__=="__main__": main()
