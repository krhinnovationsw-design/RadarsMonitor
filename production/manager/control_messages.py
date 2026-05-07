from __future__ import annotations

from pathlib import Path
from typing import Any

from production.proto import communication_pb2 as pb


LOG_LEVELS = {
    "debug": pb.LOG_DEBUG,
    "info": pb.LOG_INFO,
    "warning": pb.LOG_WARNING,
    "warn": pb.LOG_WARNING,
    "error": pb.LOG_ERROR,
}


def log_level(value: str | None) -> int:
    return LOG_LEVELS.get(str(value or "info").lower(), pb.LOG_INFO)


def wrap(payload_case: str, payload: Any | None = None) -> pb.Message:
    message = pb.Message()
    target = getattr(message, payload_case)
    if payload is None:
        target.SetInParent()
    else:
        target.CopyFrom(payload)
    return message


def _endpoint(connect: str, topic: str = "") -> pb.ZMQEndpoint:
    return pb.ZMQEndpoint(connect=connect, topic=topic)


def _storage(max_file_bytes: int, max_total_bytes: int) -> pb.StreamStorage:
    return pb.StreamStorage(max_file_bytes=max_file_bytes, max_total_bytes=max_total_bytes)


def build_radar_init(runtime: dict[str, Any], endpoints: dict[str, dict[str, str]]) -> pb.Message:
    radar_cfg = runtime.get("radar") or {}
    if not isinstance(radar_cfg, dict):
        radar_cfg = {}
    heartbeat_ms = int((runtime.get("manager") or {}).get("heartbeat_ms", 1000))
    request = pb.RadarInitRequest(
        log_level=log_level(radar_cfg.get("log_level", "info")),
        heartbeat_ms=heartbeat_ms,
        debug_pub=_endpoint(endpoints["radar_debug"]["bind"], "radar_debug"),
        tracks_pub=_endpoint(endpoints["radar_tracks"]["bind"], "radar_det"),
    )
    radars = radar_cfg.get("radars") or []
    if isinstance(radars, list):
        for item in radars:
            if not isinstance(item, dict):
                continue
            config_content = ""
            config_file = item.get("config_file")
            if config_file:
                path = Path(str(config_file))
                if not path.is_absolute():
                    path = Path(str(runtime.get("source_runtime_path", "."))).parent / path
                if path.exists():
                    config_content = path.read_text(encoding="utf-8")
            request.radar_config.append(
                pb.RadarConfig(
                    r_id=int(item.get("id", item.get("r_id", 0))),
                    ip=str(item.get("ip", "localhost")),
                    conf_port=str(item.get("conf_port", item.get("config_port", "5000"))),
                    data_port=str(item.get("data_port", "5001")),
                    config_content=config_content,
                )
            )
    return wrap("radar_init_req", request)


def build_recorder_init(runtime: dict[str, Any], endpoints: dict[str, dict[str, str]]) -> pb.Message:
    recorder = runtime.get("recorder") or {}
    if not isinstance(recorder, dict):
        recorder = {}
    max_file_bytes = int(recorder.get("max_file_bytes", 1_073_741_824))
    max_total_bytes = int(recorder.get("max_total_bytes", 1_000_000_000_000))
    storage = _storage(max_file_bytes, max_total_bytes)
    request = pb.RecorderInitRequest(
        log_level=log_level(recorder.get("log_level", "info")),
        vis_det=_endpoint(endpoints["vis_detections"]["connect"]),
        radar_det=_endpoint(endpoints["radar_tracks"]["connect"]),
        radar_debug=_endpoint(endpoints["radar_debug"]["connect"]),
        imu=_endpoint(endpoints["imu"]["connect"]),
        vis_det_storage=storage,
        radar_det_storage=storage,
        radar_debug_storage=storage,
        imu_storage=storage,
    )
    return wrap("recorder_init_req", request)


def build_record_mask(recordings_dir: Path, enable: bool) -> pb.Message:
    mask = pb.RecorderRecordMask()
    for stream in ("vis_det", "radar_det", "radar_debug", "imu"):
        update = getattr(mask, stream)
        if enable:
            absolute_dir = recordings_dir / stream
            absolute_dir.mkdir(parents=True, exist_ok=True)
            update.set.absolute_dir = str(absolute_dir.resolve())
        else:
            update.unset.SetInParent()
    return wrap("recorder_record_mask", mask)


def build_radar_toggle(installment: int, enabled: bool) -> pb.Message:
    toggle = pb.RadarToggleID()
    toggle.radars_to_toggle.append(pb.RadarSingleToggleID(r_id=int(installment), state=bool(enabled)))
    return wrap("radar_toggle_id", toggle)


def build_heartbeat_ping() -> pb.Message:
    return wrap("heartbeat_ping")
