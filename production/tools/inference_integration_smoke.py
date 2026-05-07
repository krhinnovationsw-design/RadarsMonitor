#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

import zmq

from production.manager.config_generator import generate_config
from production.manager.manager import Manager
from video_holes.runtime_loader import StreamConfig
from video_holes.stream_router import VideoStreamRouter


def _set_tcp(endpoints: dict[str, dict[str, str]], name: str, port: int) -> None:
    endpoints[name]["bind"] = f"tcp://*:{port}"
    endpoints[name]["connect"] = f"tcp://127.0.0.1:{port}"


def _offset_endpoints(endpoints: dict[str, dict[str, str]], base_port: int) -> None:
    ports = {
        "ui_telemetry_pub": base_port,
        "ui_commands_pub": base_port + 1,
        "telemetry_ingress": base_port + 2,
        "manager_to_radar": base_port + 11,
        "radar_to_manager": base_port + 12,
        "manager_to_recorder": base_port + 13,
        "recorder_to_manager": base_port + 14,
        "manager_to_motion": base_port + 15,
        "motion_to_manager": base_port + 16,
        "manager_to_inference": base_port + 17,
        "inference_to_manager": base_port + 18,
        "manager_to_gpio": base_port + 19,
        "gpio_to_manager": base_port + 20,
        "radar_tracks": base_port + 21,
        "radar_debug": base_port + 22,
        "vis_detections": base_port + 23,
        "imu": base_port + 24,
        "recorder_status": base_port + 25,
    }
    for name, port in ports.items():
        _set_tcp(endpoints, name, port)


def _collect(endpoint: str, duration_sec: float, out: dict[str, Any]) -> None:
    ctx = zmq.Context.instance()
    sock = ctx.socket(zmq.SUB)
    sock.connect(endpoint)
    sock.setsockopt(zmq.SUBSCRIBE, b"")
    sock.setsockopt(zmq.RCVTIMEO, 100)
    deadline = time.monotonic() + duration_sec
    while time.monotonic() < deadline:
        try:
            topic_b, payload_b = sock.recv_multipart()
        except zmq.Again:
            continue
        topic = topic_b.decode("utf-8", errors="replace")
        out.setdefault("topics", set()).add(topic)
        try:
            payload = json.loads(payload_b.decode("utf-8"))
        except json.JSONDecodeError:
            continue
        if topic == "video/health":
            out.setdefault("video_health", []).append(payload)
        elif topic == "sys/health":
            out.setdefault("health", []).append(payload)
    sock.close(linger=0)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Phase 8 inference integration smoke test on alternate ports")
    parser.add_argument("--runtime", default="runtime.yaml")
    parser.add_argument("--run-root", default="/tmp/radarsmonitor_phase8_smoke")
    parser.add_argument("--base-port", type=int, default=7057)
    parser.add_argument("--duration-sec", type=float, default=7.0)
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-8s %(name)s %(message)s",
    )
    config = generate_config(args.runtime, run_root=Path(args.run_root), no_ui=True)
    _offset_endpoints(config.endpoints, args.base_port)
    config.runtime["endpoints"] = config.endpoints

    inference_config_path = config.process_configs["inference"]
    inference_config = json.loads(inference_config_path.read_text(encoding="utf-8"))
    inference_config["telemetry_endpoint"] = config.endpoints["telemetry_ingress"]["connect"]
    inference_config["vis_detections_bind"] = config.endpoints["vis_detections"]["bind"]
    inference_config["vis_detections_connect"] = config.endpoints["vis_detections"]["connect"]
    if inference_config.get("streams"):
        inference_config["streams"][0]["infer_uri"] = "rtsp://127.0.0.1:8554/annotated/cam0"
    inference_config_path.write_text(json.dumps(inference_config, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    collected: dict[str, Any] = {"topics": set(), "video_health": [], "health": []}
    collector = threading.Thread(
        target=_collect,
        args=(config.endpoints["ui_telemetry_pub"]["connect"], args.duration_sec + 1.5, collected),
        daemon=True,
    )
    manager = Manager(config, log_level=args.log_level)
    collector.start()

    def stop_inference() -> None:
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            proc = manager.processes["inference"].proc
            if proc is not None and proc.poll() is None:
                proc.terminate()
                return
            time.sleep(0.05)

    stopper = threading.Timer(2.5, stop_inference)
    stopper.start()
    manager.run(duration_sec=args.duration_sec)
    stopper.cancel()
    collector.join(timeout=2.0)

    streams = {
        0: StreamConfig(
            id=0,
            key="cam0",
            label="Cam 0",
            raw_uri="rtsp://127.0.0.1:8554/raw/cam0",
        )
    }
    router = VideoStreamRouter(streams, health_ttl_sec=0.2)
    first_health = collected.get("video_health", [{}])[0] if collected.get("video_health") else {}
    router.update_health(first_health)
    selected_annotated = router.select(0)
    time.sleep(0.25)
    selected_fallback = router.select(0)

    health_messages = collected.get("health", [])
    inference_exited = any(
        ((health.get("processes") or {}).get("inference") or {}).get("state") == "exited"
        and ((health.get("processes") or {}).get("radar") or {}).get("state") == "running"
        for health in health_messages
    )
    video_health = collected.get("video_health", [])
    health_streams = (video_health[0].get("streams") if video_health else []) or []
    checks = {
        "inference_rtsp_config": bool((inference_config.get("rtsp_output") or {}).get("port")),
        "video_health_topic": bool(video_health),
        "annotated_health": any(stream.get("infer_ok") and stream.get("infer_uri") for stream in health_streams),
        "detections_topic": any(topic.startswith("cam/") or topic.startswith("ir/") for topic in collected["topics"]),
        "manager_survives_inference_exit": inference_exited,
        "router_selects_annotated": bool(selected_annotated and selected_annotated.uri == "rtsp://127.0.0.1:8554/annotated/cam0"),
        "router_falls_back_raw": bool(selected_fallback and selected_fallback.uri == "rtsp://127.0.0.1:8554/raw/cam0"),
    }
    print(f"run_dir={config.run_dir}")
    print(f"topics={sorted(collected['topics'])}")
    print(f"video_health_count={len(video_health)}")
    print(f"inference_state={manager.processes['inference'].state}")
    print(f"checks={checks}")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
