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
        if topic == "sys/health":
            out["last_health"] = payload
    sock.close(linger=0)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Phase 4 independent simulator smoke test on alternate ports")
    parser.add_argument("--runtime", default="runtime.yaml")
    parser.add_argument("--run-root", default="/tmp/radarsmonitor_phase4_smoke")
    parser.add_argument("--base-port", type=int, default=6057)
    parser.add_argument("--duration-sec", type=float, default=6.0)
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-8s %(name)s %(message)s",
    )
    config = generate_config(args.runtime, run_root=Path(args.run_root), no_ui=True)
    _offset_endpoints(config.endpoints, args.base_port)
    config.runtime["endpoints"] = config.endpoints

    collected: dict[str, Any] = {"topics": set()}
    collector = threading.Thread(
        target=_collect,
        args=(config.endpoints["ui_telemetry_pub"]["connect"], args.duration_sec + 1.0, collected),
        daemon=True,
    )
    collector.start()
    manager = Manager(config, log_level=args.log_level)
    manager.run(duration_sec=args.duration_sec)
    collector.join(timeout=2.0)

    topics: set[str] = collected.get("topics", set())
    health = collected.get("last_health") or {}
    child_status = health.get("child_status") or {}
    required_status = {"radar", "motion", "inference", "recorder", "gpio"}
    checks = {
        "radar_topic": any(topic.startswith("radar/") for topic in topics),
        "motion_topic": "motion/state" in topics,
        "video_health_topic": "video/health" in topics,
        "camera_detection_topic": any(topic.startswith("cam/") or topic.startswith("ir/") for topic in topics),
        "gpio_mask_topic": "sys/mask" in topics,
        "manager_health_topic": "sys/health" in topics,
        "child_status": required_status.issubset(set(child_status)),
    }
    print(f"run_dir={config.run_dir}")
    print(f"topics={sorted(topics)}")
    print(f"child_status={sorted(child_status)}")
    print(f"checks={checks}")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
