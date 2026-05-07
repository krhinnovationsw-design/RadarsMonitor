#!/usr/bin/env python3
from __future__ import annotations

import argparse
import inspect
from pathlib import Path

from production.inference import inference_process
from production.manager.config_generator import generate_config
from production.manager import manager as manager_module
from video_holes import direct_tile, hole_pool
from video_holes.runtime_loader import StreamConfig
from video_holes.stream_router import VideoStreamRouter


def _set_tcp(endpoints: dict[str, dict[str, str]], name: str, port: int) -> None:
    endpoints[name]["bind"] = f"tcp://*:{port}"
    endpoints[name]["connect"] = f"tcp://127.0.0.1:{port}"


def _offset_endpoints(endpoints: dict[str, dict[str, str]], base_port: int) -> None:
    names = [
        "ui_telemetry_pub",
        "ui_commands_pub",
        "telemetry_ingress",
        "manager_to_radar",
        "radar_to_manager",
        "manager_to_recorder",
        "recorder_to_manager",
        "manager_to_motion",
        "motion_to_manager",
        "manager_to_inference",
        "inference_to_manager",
        "manager_to_gpio",
        "gpio_to_manager",
        "radar_tracks",
        "radar_debug",
        "vis_detections",
        "imu",
        "recorder_status",
    ]
    for offset, name in enumerate(names):
        _set_tcp(endpoints, name, base_port + offset)


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate annotated-stream UI/inference contract without launching cameras")
    parser.add_argument("--runtime", default="runtime.yaml")
    parser.add_argument("--run-root", default="/tmp/radarsmonitor_annotated_contract")
    parser.add_argument("--base-port", type=int, default=7457)
    args = parser.parse_args()

    config = generate_config(args.runtime, run_root=Path(args.run_root), profile="sim", no_ui=True)
    _offset_endpoints(config.endpoints, args.base_port)
    config.runtime["endpoints"] = config.endpoints
    inference_cfg = config.process_configs["inference"].read_text(encoding="utf-8")
    manager_source = inspect.getsource(manager_module.Manager._build_processes)

    streams = {
        0: StreamConfig(id=0, key="cam0", label="Cam 0", raw_uri="rtsp://camera/raw/0"),
        1: StreamConfig(id=1, key="cam1", label="Cam 1", raw_uri="rtsp://camera/raw/1"),
    }
    router = VideoStreamRouter(streams, health_ttl_sec=0.2)
    router.update_health(
        {
            "streams": [
                {"stream_id": 0, "raw_ok": True, "infer_ok": True, "infer_uri": "rtp://127.0.0.1:5400?codec=h264&payload=96"},
                {"stream_id": 1, "raw_ok": True, "infer_ok": False},
            ]
        }
    )
    selected_annotated = router.select(0)
    selected_raw = router.select(1)

    source = inspect.getsource(inference_process.DeepStreamRtspInferenceProcess)
    hole_pool_source = inspect.getsource(hole_pool.VideoHolePool.update_stream_health)
    hole_pool_apply_source = inspect.getsource(hole_pool.VideoHolePool.apply_regions)
    hole_pool_all_source = inspect.getsource(hole_pool.VideoHolePool)
    direct_tile_source = inspect.getsource(direct_tile.DirectRtspTile.ensure_stream)
    direct_tile_pipeline_source = inspect.getsource(direct_tile.DirectRtspTile)
    manager_process_source = inspect.getsource(manager_module.Manager._build_processes)
    manager_command_source = inspect.getsource(manager_module.Manager._handle_ui_command)
    checks = {
        "manager_launches_rtsp_inference": "--deepstream-rtsp" in manager_source and "deepstream_visual" not in manager_source,
        "manager_passes_inference_control": "--control-connect" in manager_process_source and "manager_to_inference" in manager_process_source,
        "manager_forwards_active_streams": "video_active_streams" in manager_command_source and "inference_control_pub" in manager_command_source,
        "config_has_annotated_uris": "rtp://127.0.0.1:5400?codec=h264&payload=96" in inference_cfg,
        "router_selects_annotated": bool(selected_annotated and selected_annotated.uri == "rtp://127.0.0.1:5400?codec=h264&payload=96"),
        "router_keeps_raw_when_infer_unhealthy": bool(selected_raw and selected_raw.uri == "rtsp://camera/raw/1"),
        "hole_pool_reselects_on_video_health": "self.router.update_health(payload)" in hole_pool_source and "ensure_stream(stream)" in hole_pool_source,
        "deepstream_render_mode_does_not_decode_in_ui": 'self.render_mode == "deepstream"' in hole_pool_apply_source and "continue" in hole_pool_apply_source and "active_display_targets" in hole_pool_all_source,
        "direct_tile_restarts_on_uri_change": "self.stream.uri == stream.uri" in direct_tile_source and "self.start(stream)" in direct_tile_source,
        "direct_tile_accepts_rtp_annotated": 'parsed.scheme in {"rtp", "udp"}' in direct_tile_pipeline_source and '_build_rtp_pipeline' in direct_tile_pipeline_source,
        "pipeline_has_tee": '_make("tee"' in source,
        "pipeline_has_active_output_valves": '_make("valve"' in source and "active_stream_ids" in source,
        "pipeline_caps_annotated_outputs": "max_active_outputs" in source and "ordered[: self.max_active_outputs]" in source,
        "pipeline_has_direct_display_sinks": "nveglglessink" in source and "set_window_handle" in source and "display_valves" in source,
        "encoder_is_low_latency_tuned": "maxperf-enable" in source and "preset-level" in source and "output-io-mode" in source,
        "active_valves_only_gate_video_outputs": "valve.set_property(\"drop\"" in source and "_add_sources(mux)" in source and "_add_output_branches(demux)" in source,
        "deepstream_publishes_detection_metadata": "_queue_detection_payload" in source and "_drain_detection_events" in source and "/detections" in source,
        "pipeline_has_source_queue": 'src_queue_' in source,
        "pipeline_has_rtsp_queue": 'rtsp_queue_' in source,
        "queues_are_leaky_one_buffer": "_configure_low_latency_queue" in source and '"max-size-buffers", 1' in inspect.getsource(inference_process._configure_low_latency_queue),
        "pipeline_keeps_nvmm": "video/x-raw(memory:NVMM)" in source,
        "pipeline_forces_red_bboxes": "rect_params.border_color.set(1.0, 0.0, 0.0, 1.0)" in source,
        "pipeline_does_not_need_gst_rtsp_server": "GstRtspServer" not in source,
        "no_deepstream_app_window_path": "deepstream-app" not in source,
    }
    print(f"run_dir={config.run_dir}")
    print("inference_command_contract=python -m production.inference.inference_process ... --deepstream-rtsp")
    print(f"checks={checks}")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
