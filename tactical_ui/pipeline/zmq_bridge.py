"""
ZmqBridge — background QThread for the UI.

Subscribes to the unified ZMQ PUB bus on :5557.
Emits Qt signals for each message type so all UI updates happen in main thread.
Auto-falls-back to realistic mock if no server found within 2 seconds.

Topics consumed:
  radar/N/tracks      — from C++ radar tracker (8 radars, 2 per corner)
  cam/N/detections    — from DeepStream day YOLO (8 day cameras)
  ir/N/detections     — from DeepStream IR YOLO  (8 night cameras)
  motion/state        — PARKED | MOVING | UNCERTAIN (3-of-5 IMU vote)
  sys/health          — Jetson metrics + process statuses
  sys/mask            — per-channel thermal mask
  alert/event         — fired alerts (from alert-engine)
  cmd/control         — UI commands from scenario_cli or manager

This process DOES NOT subscribe to: hb/* (heartbeats), raw radar frames
on :5555, or protobuf manager messages on :5558. Those are other processes.
"""
from __future__ import annotations
import json, logging, math, random, time
from PyQt6.QtCore import QThread, pyqtSignal
from style.theme import CORNER_NAMES, CORNER_POS, RADAR_AZ_OFFSETS

logger = logging.getLogger("zmq_bridge")

try:
    import zmq; _ZMQ = True
except ImportError:
    zmq = None; _ZMQ = False


class ZmqBridge(QThread):
    radar_tracks_received = pyqtSignal(dict)
    detections_received   = pyqtSignal(dict)
    motion_state_changed  = pyqtSignal(str)
    health_updated        = pyqtSignal(dict)
    video_health_updated  = pyqtSignal(dict)
    mask_updated          = pyqtSignal(dict)
    alert_received        = pyqtSignal(dict)
    command_received      = pyqtSignal(dict)
    bus_connected         = pyqtSignal()
    bus_disconnected      = pyqtSignal()

    def __init__(self, host: str = "127.0.0.1", pub_port: int = 5557, parent=None):
        super().__init__(parent)
        self.host     = host
        self.pub_port = pub_port
        self._running = False

    def stop(self): self._running = False

    def run(self):
        if not _ZMQ:
            logger.warning("pyzmq not installed — local presentation mode")
            self._run_mock(); return

        ctx  = zmq.Context()
        sock = ctx.socket(zmq.SUB)
        sock.connect(f"tcp://{self.host}:{self.pub_port}")
        for t in [b"radar/", b"cam/", b"ir/", b"motion/", b"video/",
                  b"sys/", b"alert/", b"cmd/"]:
            sock.setsockopt(zmq.SUBSCRIBE, t)
        sock.setsockopt(zmq.RCVTIMEO, 100)

        self._running = True
        # Probe for 2 seconds
        probe = time.time() + 2.0; got = False
        while time.time() < probe and self._running:
            try:
                sock.recv_multipart(flags=zmq.NOBLOCK); got = True; break
            except: time.sleep(0.05)

        if not got:
            logger.warning(f"No ZMQ data on :{self.pub_port} — local presentation mode")
            sock.close(); ctx.term()
            self._run_mock(); return

        self.bus_connected.emit()
        logger.info(f"ZMQ SUB connected: tcp://{self.host}:{self.pub_port}")

        while self._running:
            try:
                parts = sock.recv_multipart(flags=zmq.NOBLOCK)
                if len(parts) >= 2:
                    self._dispatch(parts[0], parts[1])
            except: time.sleep(0.005)

        sock.close(); ctx.term()
        self.bus_disconnected.emit()

    def _dispatch(self, topic: bytes, payload: bytes):
        try: data = json.loads(payload.decode())
        except: return
        if   topic.startswith(b"radar/"): self.radar_tracks_received.emit(data)
        elif topic.startswith(b"cam/") or topic.startswith(b"ir/"):
            self.detections_received.emit(data)
        elif topic.startswith(b"motion/"):
            self.motion_state_changed.emit(data.get("state","UNCERTAIN"))
        elif topic.startswith(b"sys/health"): self.health_updated.emit(data)
        elif topic.startswith(b"video/health"): self.video_health_updated.emit(data)
        elif topic.startswith(b"sys/mask"):   self.mask_updated.emit(data)
        elif topic.startswith(b"alert/"):     self.alert_received.emit(data)
        elif topic.startswith(b"cmd/"):       self.command_received.emit(data)

    # ── Mock mode — realistic 8-installment simulation ────────────────────────
    def _run_mock(self):
        self._running = True
        self.bus_connected.emit()
        logger.info("ZmqBridge MOCK — 8 installments, 4 corners, 16 camera channels")
        logger.info(f"  Radar FOV={75}°  Day FOV={48}°  Night FOV={54}°")
        logger.info(f"  2 radars/corner at ±10°  |  4 corners: FL FR RL RR")

        # One target per corner walking in from ~45m
        targets = []
        for ci in range(4):
            for ri in range(2):   # 2 radar installments per corner
                inst = ci * 2 + ri
                targets.append({
                    "id":    inst + 1,
                    "inst":  inst,
                    "corner": ci,
                    "dist":  42.0 + inst * 3.0,
                    "az":    (inst * 12 - 28) * ((-1) ** inst) * 0.7,
                    "speed": 0.80 + inst * 0.025,
                })

        tick = 0; last_motion = "PARKED"

        while self._running:
            time.sleep(0.1); tick += 1
            # Presentation fallback stays parked. Motion randomness made demos collapse.
            moving = False
            motion = "PARKED"
            if motion != last_motion:
                self.motion_state_changed.emit(motion)
                logger.info(f"MOTION state={motion}")
                last_motion = motion

            if moving:
                if tick % 10 == 0: self._emit_health(tick)
                continue

            ts = int(time.time() * 1e9)
            for t in targets:
                t["dist"] = max(1.2, t["dist"] - t["speed"] * 0.1)
                t["az"]  += (random.random() - 0.5) * 0.3

                cx, cy = CORNER_POS[t["corner"]]
                az_r   = math.radians(t["az"])
                xm     = cx + t["dist"] * math.sin(az_r)
                ym     = cy + t["dist"] * math.cos(az_r)
                conf   = min(0.97, 0.50 + (46 - min(t["dist"], 46)) / 46 * 0.47)

                # Radar track (one emit per installment)
                self.radar_tracks_received.emit({
                    "ts_ns": ts, "corner": t["corner"],
                    "installment": t["inst"],
                    "channel": t["inst"],
                    "radar_az_offset": RADAR_AZ_OFFSETS[t["inst"] % 2],
                    "fov_deg": 75.0,
                    "tracks": [{"id":t["id"],"x":round(xm,3),"y":round(ym,3),"z":0.0,
                                "range":round(t["dist"],2),"doppler":round(-t["speed"],3),
                                "conf":round(conf,3),"class":"h",
                                "age":round(tick*0.1,1),"missed":0}]})

                # Alert when close enough
                if t["dist"] < 35:
                    sev  = "CRITICAL" if t["dist"]<10 else "WARNING" if t["dist"]<25 else "DETECTED"
                    srcs = ["radar"]
                    if t["dist"] < 42: srcs.append("day")
                    if t["dist"] < 38: srcs.append("night")
                    self.alert_received.emit({
                        "track_id":t["id"],"corner":t["corner"],
                        "installment":t["inst"],"range_m":round(t["dist"],1),
                        "x_m":round(xm,3),"y_m":round(ym,3),
                        "conf":round(conf,3),"sources":srcs,"severity":sev})

                if t["dist"] <= 1.5:
                    t["dist"] = 42 + random.random() * 10
                    t["az"]   = (random.random() - 0.5) * 50

            if tick % 10 == 0: self._emit_health(tick)

    def _emit_health(self, tick):
        self.health_updated.emit({
            "cpu_pct":22+random.random()*4,"gpu_pct":78+random.random()*3,
            "temp_ext_c":42.1+random.random()*0.5,"temp_soc_c":61.3+random.random()*1,
            "disk_used_pct":38.4+tick*0.0002,"recording":True,
            "processes":{p:"ok" for p in ["manager","motion-monitor","fusion-engine",
                                           "alert-engine","recorder","infer-day","infer-night"]}})
