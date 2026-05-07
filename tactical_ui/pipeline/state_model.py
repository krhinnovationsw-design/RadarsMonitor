"""RadarsMonitor UI state model.

Production intent:
- UI consumes only metadata over ZMQ.
- DeepStream owns video decode/rendering; no frames enter Qt/Python.
- Inference/video OSD owns detection boxes; UI alerts only drive non-video chrome.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Optional

from style.theme import installment_corner, cameras_for_layout, CORNER_NAMES
from pipeline.installation_config import DEFAULT_RADAR_SCOPE, RadarScopeConfig

logger = logging.getLogger(__name__)


@dataclass
class TrackState:
    track_id: int | str
    installment: int
    corner: int
    x_m: float
    y_m: float
    z_m: float = 0.0
    range_m: float = 0.0
    doppler: float = 0.0
    conf: float = 0.8
    target_class: str = "person"
    sources: list[str] = field(default_factory=lambda: ["radar"])
    mode: str = "radar"
    bbox: Optional[list[float]] = None  # reserved for inference metadata; UI does not paint it
    last_seen: float = field(default_factory=time.monotonic)
    hits: int = 1


@dataclass
class AlertState:
    track_id: int | str
    installment: int
    corner: int
    range_m: float
    x_m: float
    y_m: float
    conf: float
    sources: list[str]
    severity: str
    bbox: Optional[list[float]] = None
    last_seen: float = field(default_factory=time.monotonic)


class UIStateModel:
    def __init__(self):
        self.motion_state = "PARKED"
        self.tracks: list[TrackState] = []
        self.alerts: list[AlertState] = []
        self.mask: dict = {}
        self.cpu_pct = 0.0
        self.gpu_pct = 0.0
        self.temp_ext_c = 0.0
        self.temp_soc_c = 0.0
        self.disk_used_pct = 0.0
        self.recording = False
        self.processes: dict = {}
        self.installment_enabled = [True] * 8
        self.camera_layout = "8day"
        self.custom_grid: list[tuple[int, bool]] | None = None
        self.production_video = False
        self.radar_scope_config: RadarScopeConfig = DEFAULT_RADAR_SCOPE

    @staticmethod
    def _has_camera_source(sources: list[str]) -> bool:
        return any(str(src).lower() in ("day", "cam", "ir", "night", "thermal") for src in sources)

    def update_from_radar(self, data: dict):
        corner = int(data.get("corner", 0))
        inst = int(data.get("installment", corner * 2))
        if not 0 <= inst < 8 or not self.installment_enabled[inst]:
            return
        for raw in data.get("tracks", []):
            tid = raw.get("id", raw.get("track_id", f"radar-{inst}"))
            rng = float(raw.get("range", raw.get("range_m", 0)) or 0)
            new_t = TrackState(
                track_id=tid,
                installment=inst,
                corner=corner,
                x_m=float(raw.get("x", raw.get("x_m", 0)) or 0),
                y_m=float(raw.get("y", raw.get("y_m", rng)) or 0),
                z_m=float(raw.get("z", 0) or 0),
                range_m=rng,
                doppler=float(raw.get("doppler", 0) or 0),
                conf=float(raw.get("conf", 0.8) or 0.8),
                target_class=str(raw.get("class", "person")),
                sources=["radar"],
                mode="radar",
            )
            self._upsert(new_t)
        self.tracks.sort(key=lambda t: t.range_m or 999)

    def update_from_detection(self, data: dict):
        corner = int(data.get("corner", 0))
        inst = int(data.get("installment", (int(data.get("channel", corner * 2)) // 2)))
        mode = str(data.get("mode", "day")).lower().replace("night", "ir")
        if not 0 <= inst < 8 or not self.installment_enabled[inst]:
            return

        for obj in data.get("objects", []):
            label = str(obj.get("class", "person")).lower()
            if label not in ("person", "pedestrian", "human", "object"):
                continue
            nearest = self._nearest_radar(inst)
            if nearest:
                range_m = nearest.range_m
                x_m = nearest.x_m
                y_m = nearest.y_m
                tid = nearest.track_id
                sources = sorted(set(nearest.sources + [mode]))
            else:
                # Camera-only fallback: range is approximate and used only for UI severity.
                range_m = float(obj.get("range_m", 18.0) or 18.0)
                x_m = float(obj.get("x_m", 0.0) or 0.0)
                y_m = float(obj.get("y_m", range_m) or range_m)
                tid = obj.get("track_id", f"{mode}-{inst}")
                sources = [mode]
            new_t = TrackState(
                track_id=tid,
                installment=inst,
                corner=corner,
                x_m=x_m,
                y_m=y_m,
                range_m=range_m,
                conf=float(obj.get("conf", 0.5) or 0.5),
                target_class="person",
                sources=sources,
                mode=mode,
                bbox=None,
            )
            tracked = self._upsert(new_t)
            self._upsert_alert_from_track(tracked)
            # Camera bboxes belong to the inference/video OSD, not Qt overlays.
        self.tracks.sort(key=lambda t: t.range_m or 999)

    def update_alert(self, data: dict):
        tid = data.get("track_id", 0)
        inst = int(data.get("installment", int(data.get("corner", 0)) * 2))
        if not 0 <= inst < 8 or not self.installment_enabled[inst]:
            return
        r = float(data.get("range_m", 50.0) or 50.0)
        self.alerts = [a for a in self.alerts if not (a.track_id == tid and a.installment == inst)]
        self.alerts.append(AlertState(
            track_id=tid,
            installment=inst,
            corner=int(data.get("corner", installment_corner(inst))),
            range_m=r,
            x_m=float(data.get("x_m", 0.0) or 0.0),
            y_m=float(data.get("y_m", 0.0) or 0.0),
            conf=float(data.get("conf", 0.8) or 0.8),
            sources=list(data.get("sources", [])),
            severity=self._severity(r),
            bbox=None,
        ))
        self.alerts.sort(key=lambda a: a.range_m)

    def _upsert_alert_from_track(self, track: TrackState) -> None:
        camera_sources = [src for src in track.sources if str(src).lower() in ("day", "cam", "ir", "night")]
        if not camera_sources:
            return
        if track.hits < 3 or track.conf < 0.30:
            return
        self.alerts = [
            alert
            for alert in self.alerts
            if not (alert.track_id == track.track_id and alert.installment == track.installment)
        ]
        self.alerts.append(
            AlertState(
                track_id=track.track_id,
                installment=track.installment,
                corner=track.corner,
                range_m=track.range_m,
                x_m=track.x_m,
                y_m=track.y_m,
                conf=track.conf,
                sources=track.sources,
                severity=self._severity(track.range_m),
                bbox=track.bbox,
            )
        )
        self.alerts.sort(key=lambda alert: alert.range_m)

    def update_health(self, d: dict):
        self.cpu_pct = d.get("cpu_pct", self.cpu_pct)
        self.gpu_pct = d.get("gpu_pct", self.gpu_pct)
        self.temp_ext_c = d.get("temp_ext_c", self.temp_ext_c)
        self.temp_soc_c = d.get("temp_soc_c", self.temp_soc_c)
        self.disk_used_pct = d.get("disk_used_pct", self.disk_used_pct)
        self.recording = d.get("recording", self.recording)
        self.processes = d.get("processes", self.processes)

    def update_mask(self, d: dict):
        for k, v in d.get("channels", {}).items():
            self.mask[k] = v
            try:
                idx = int(k)
                self.installment_enabled[idx] = bool(v.get("enabled", True))
            except Exception:
                pass

    def handle_command(self, data: dict):
        cmd = data.get("cmd", "")
        if cmd == "disable_sector":
            ci = data.get("corner", -1)
            if 0 <= ci <= 3:
                self.set_corner_enabled(ci, False)
                logger.info("CMD: corner %s DISABLED", CORNER_NAMES[ci])
        elif cmd == "enable_sector":
            ci = data.get("corner", -1)
            if 0 <= ci <= 3:
                self.set_corner_enabled(ci, True)
        elif cmd in ("disable_installment", "enable_installment"):
            idx = int(data.get("installment", -1))
            if 0 <= idx <= 7:
                self.set_installment_enabled(idx, cmd.startswith("enable"))
        elif cmd == "set_layout":
            self.camera_layout = data.get("layout", self.camera_layout)
            self.custom_grid = None
        elif cmd == "set_tile":
            slot = int(data.get("slot", -1))
            inst = int(data.get("installment", 0))
            is_night = bool(data.get("is_night", False))
            if self.custom_grid is None:
                self.custom_grid = list(cameras_for_layout(self.camera_layout))
            if 0 <= slot < len(self.custom_grid):
                self.custom_grid[slot] = (inst, is_night)
        elif cmd == "ping":
            logger.info("CMD: ping")

    def set_installment_enabled(self, idx: int, enabled: bool):
        if 0 <= idx < 8:
            self.installment_enabled[idx] = bool(enabled)
            if not enabled:
                self.tracks = [t for t in self.tracks if t.installment != idx]
                self.alerts = [a for a in self.alerts if a.installment != idx]

    def set_corner_enabled(self, ci: int, enabled: bool):
        if 0 <= ci < 4:
            self.set_installment_enabled(ci * 2, enabled)
            self.set_installment_enabled(ci * 2 + 1, enabled)

    def reset_detection_state(self):
        self.tracks.clear()
        self.alerts.clear()
        self.camera_layout = "8day"
        self.custom_grid = None

    def clear_stale(self):
        now = time.monotonic()
        self.tracks = [t for t in self.tracks if self.installment_enabled[t.installment] and (now - t.last_seen) < 2.5]
        live = {(t.track_id, t.installment) for t in self.tracks}
        next_alerts: list[AlertState] = []
        for alert in self.alerts:
            if not self.installment_enabled[alert.installment]:
                continue
            age = now - alert.last_seen
            if self._has_camera_source(alert.sources):
                if age < 3.2:
                    next_alerts.append(alert)
                continue
            if age < 2.7 and (alert.track_id, alert.installment) in live:
                next_alerts.append(alert)
        self.alerts = next_alerts

    def corner_alert(self, ci: int) -> AlertState | None:
        return next((a for a in self.alerts if a.corner == ci), None)

    def installment_alert(self, idx: int) -> AlertState | None:
        return next((a for a in self.alerts if a.installment == idx), None)

    def top_alert(self) -> AlertState | None:
        return self.alerts[0] if self.alerts else None

    def corner_enabled(self, ci: int) -> bool:
        return self.installment_enabled[ci * 2] or self.installment_enabled[ci * 2 + 1]

    def visible_cameras(self) -> list[tuple[int, bool]]:
        return self.custom_grid if self.custom_grid is not None else cameras_for_layout(self.camera_layout)

    def _upsert(self, new: TrackState) -> TrackState:
        now = time.monotonic()
        new.last_seen = now
        for i, old in enumerate(self.tracks):
            same_id = old.track_id == new.track_id and old.installment == new.installment
            same_tile_fusion = old.installment == new.installment and ("radar" in old.sources or "radar" in new.sources) and (set(old.sources) & set(new.sources) or old.mode != new.mode)
            if same_id or same_tile_fusion:
                alpha = 0.16 if old.hits >= 4 else 0.34
                if new.range_m <= 0:
                    new.range_m = old.range_m
                new.x_m = old.x_m * (1 - alpha) + new.x_m * alpha
                new.y_m = old.y_m * (1 - alpha) + new.y_m * alpha
                new.range_m = old.range_m * (1 - alpha) + new.range_m * alpha
                new.conf = max(old.conf * 0.85, new.conf)
                new.sources = sorted(set(old.sources) | set(new.sources))
                new.hits = min(99, old.hits + 1)
                new.bbox = new.bbox or old.bbox
                self.tracks[i] = new
                return new
        self.tracks.append(new)
        return new

    def _nearest_radar(self, inst: int) -> TrackState | None:
        now = time.monotonic()
        candidates = [t for t in self.tracks if t.installment == inst and "radar" in t.sources and (now - t.last_seen) < 1.6]
        if not candidates:
            return None
        return sorted(candidates, key=lambda t: (t.range_m or 999, -t.hits))[0]

    @staticmethod
    def _severity(r: float) -> str:
        return "CRITICAL" if r < 10 else "WARNING" if r < 25 else "DETECTED"

    @staticmethod
    def _normalize_bbox(v) -> Optional[list[float]]:
        if not isinstance(v, (list, tuple)) or len(v) < 4:
            return None
        vals = [float(x) for x in v[:4]]
        # Accept either normalized x1,y1,x2,y2 or pixel-ish x,y,w,h. Pixel boxes are
        # not expected here because the DeepStream bridge sends normalized coords.
        if max(vals) <= 1.5:
            x1, y1, x2, y2 = vals
        else:
            return None
        x1 = max(0.0, min(1.0, x1)); y1 = max(0.0, min(1.0, y1))
        x2 = max(0.0, min(1.0, x2)); y2 = max(0.0, min(1.0, y2))
        if x2 <= x1 or y2 <= y1:
            return None
        return [x1, y1, x2, y2]
