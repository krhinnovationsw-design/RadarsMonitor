from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[2]


class ConfigBuilderError(Exception):
    """Raised when DeepStream config generation cannot produce a valid config."""


def resolve_runtime_path(runtime: dict[str, Any], value: str | Path, *, required: bool = False) -> Path:
    path = Path(str(value)).expanduser()
    candidates: list[Path]
    if path.is_absolute():
        candidates = [path]
    else:
        source_runtime = runtime.get("source_runtime_path")
        source_parent = Path(str(source_runtime)).expanduser().resolve().parent if source_runtime else ROOT
        candidates = [
            (ROOT / path).resolve(),
            (source_parent / path).resolve(),
        ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    if required:
        raise ConfigBuilderError(f"Required path not found: {value}")
    return candidates[0]


def camera_streams_from_runtime(runtime: dict[str, Any]) -> list[dict[str, Any]]:
    user = str(runtime.get("camera_usr", "admin"))
    password = str(runtime.get("camera_pass", "password"))
    port = int(runtime.get("camera_rtsp_port", 554))
    subtype = str(runtime.get("camera_subtype", "0"))
    templates = runtime.get("camera_rtsp_templates") or [
        "rtsp://{user}:{password}@{ip}:{port}/cam/realmonitor?channel={channel}&subtype={subtype}"
    ]
    template = str(templates[0])

    streams: list[dict[str, Any]] = []
    for idx, camera in enumerate(runtime.get("camera_streams", []) or []):
        if not isinstance(camera, dict):
            continue
        raw_uri = camera.get("rtsp_url")
        if not raw_uri:
            raw_uri = template.format(
                user=quote(user, safe=""),
                password=quote(password, safe=""),
                ip=camera["ip"],
                port=port,
                channel=camera.get("channel", 1),
                subtype=camera.get("subtype", subtype),
            )
        infer_uri = camera.get("infer_rtsp_url") or camera.get("annotated_rtsp_url")
        key = str(camera.get("key", f"cam_{idx:02d}")).lower()
        is_night = bool(camera.get("is_night", any(token in key for token in ("night", "ir", "thermal"))))
        installment = int(camera.get("installment", idx // 2))
        streams.append(
            {
                "id": idx,
                "key": str(camera.get("key", f"cam_{idx:02d}")),
                "label": str(camera.get("label", f"CAM {idx:02d}")),
                "raw_uri": str(raw_uri),
                "infer_uri": str(infer_uri) if infer_uri else None,
                "enabled": bool(camera.get("enabled", True)),
                "codec": str(camera.get("codec", "h264")).lower(),
                "installment": installment,
                "mode": "ir" if is_night else "day",
            }
        )
    return streams


def _deepstream_live(runtime: dict[str, Any]) -> dict[str, Any]:
    live = runtime.get("deepstream_live") or {}
    if not isinstance(live, dict):
        live = {}
    drop_interval = int(live.get("source_drop_frame_interval", _compute_drop_frame_interval(runtime)))
    result = {
        "batch_size": int(live.get("batch_size", 16)),
        "streammux_width": int(live.get("streammux_width", 640)),
        "streammux_height": int(live.get("streammux_height", 640)),
        "batched_push_timeout_usec": int(live.get("batched_push_timeout_usec", 33000)),
        "enable_padding": bool(live.get("enable_padding", True)),
        "sink_sync": bool(live.get("sink_sync", False)),
        "rtsp_latency_ms": int(live.get("rtsp_latency_ms", runtime.get("rtsp_latency_ms", 100))),
        "source_drop_frame_interval": drop_interval,
        "pgie_interval": int(live.get("pgie_interval", _compute_pgie_interval(runtime, drop_interval=drop_interval))),
    }
    for key in (
        "detection_publish_interval_sec",
        "person_min_confidence",
        "ir_person_min_confidence",
        "tracked_person_carry_sec",
        "bbox_linger_sec",
        "display_sink_sync",
        "display_qos",
        "display_max_lateness_ns",
    ):
        if key in live:
            result[key] = live[key]
    return result


def _compute_pgie_interval(runtime: dict[str, Any], *, drop_interval: int = 0) -> int:
    target_detection_fps = float(runtime.get("det_fps", runtime.get("detection_fps", 3.0)))
    assumed_input_fps = float(runtime.get("assumed_input_fps", 30.0))
    if target_detection_fps <= 0 or assumed_input_fps <= 0:
        return 0
    # DeepStream runs PGIE once every (interval + 1) frames. If the decoder is
    # already dropping frames, compute the interval against the frames that
    # actually reach PGIE; otherwise source throttling and PGIE throttling stack.
    effective_input_fps = assumed_input_fps / max(1, drop_interval + 1)
    return max(0, int(round(effective_input_fps / target_detection_fps) - 1))


def _compute_drop_frame_interval(runtime: dict[str, Any]) -> int:
    target_source_fps = float(runtime.get("source_fps", 6.0))
    assumed_input_fps = float(runtime.get("assumed_input_fps", 30.0))
    if target_source_fps <= 0 or assumed_input_fps <= 0:
        return 0
    return max(0, int(round(assumed_input_fps / target_source_fps) - 1))


def build_inference_process_config(
    runtime: dict[str, Any],
    endpoints: dict[str, dict[str, str]],
) -> dict[str, Any]:
    streams = camera_streams_from_runtime(runtime)
    live = _deepstream_live(runtime)
    pgie_config_path = resolve_runtime_path(
        runtime,
        str(runtime.get("pgie_config_path", "configs/deepstream/config_infer_primary_yolo.txt")),
        required=True,
    )
    tracker_config = str(runtime.get("tracker_config_path", ""))
    tracker_config_path = resolve_runtime_path(runtime, tracker_config, required=False) if tracker_config else Path("")
    inference_runtime = runtime.get("inference") or {}
    if not isinstance(inference_runtime, dict):
        inference_runtime = {}
    rtsp = inference_runtime.get("rtsp") or {}
    if not isinstance(rtsp, dict):
        rtsp = {}
    rtsp_host = str(rtsp.get("host", "127.0.0.1"))
    rtsp_port = int(rtsp.get("port", 8554))
    udp_base_port = int(rtsp.get("udp_base_port", 5400))
    mount_prefix = str(rtsp.get("mount_prefix", "/infer")).rstrip("/")
    output_protocol = str(rtsp.get("protocol", rtsp.get("output_protocol", "rtp"))).lower()
    output_codec = str(rtsp.get("codec", "h264")).lower()
    render_mode = str(rtsp.get("render_mode", "deepstream")).lower()
    active_stream_ids = rtsp.get("active_stream_ids", [])
    if active_stream_ids is None:
        active_stream_ids = []

    def infer_uri_for(stream_id: int) -> str:
        if output_protocol in {"rtp", "udp"}:
            return f"rtp://{rtsp_host}:{udp_base_port + stream_id}?codec={output_codec}&payload=96"
        return f"rtsp://{rtsp_host}:{rtsp_port}{mount_prefix}/{stream_id}"

    return {
        "schema": "radarsmonitor.inference.config.v1",
        "mode": ((runtime.get("processes") or {}).get("inference") or {}).get("mode", "sim"),
        "telemetry_endpoint": endpoints["telemetry_ingress"]["connect"],
        "vis_detections_bind": endpoints["vis_detections"]["bind"],
        "vis_detections_connect": endpoints["vis_detections"]["connect"],
        "pgie_config_path": str(pgie_config_path),
        "tracker_config_path": str(tracker_config_path) if tracker_config else "",
        "use_tracker": bool(runtime.get("use_tracker", False)),
        "deepstream_live": live,
        "rtsp_output": {
            "protocol": output_protocol,
            "render_mode": render_mode,
            "host": rtsp_host,
            "port": rtsp_port,
            "udp_base_port": udp_base_port,
            "mount_prefix": mount_prefix,
            "bitrate": int(rtsp.get("bitrate", 4_000_000)),
            "codec": output_codec,
            "max_active_outputs": int(rtsp.get("max_active_outputs", 4)),
            "active_stream_ids": [int(stream_id) for stream_id in active_stream_ids],
        },
        "streams": [
            {
                **stream,
                "infer_uri": stream.get("infer_uri") or infer_uri_for(int(stream["id"])),
            }
            for stream in streams
        ],
    }
