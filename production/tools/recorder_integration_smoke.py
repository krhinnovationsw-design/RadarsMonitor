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
        elif topic == "recorder/status":
            out["recorder_status"] = payload
    sock.close(linger=0)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Phase 6 recorder integration smoke test on alternate ports")
    parser.add_argument("--runtime", default="runtime.yaml")
    parser.add_argument("--run-root", default="/tmp/radarsmonitor_phase6_smoke")
    parser.add_argument("--base-port", type=int, default=6357)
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

    collected: dict[str, Any] = {"topics": set()}
    collector = threading.Thread(
        target=_collect,
        args=(config.endpoints["ui_telemetry_pub"]["connect"], args.duration_sec + 1.0, collected),
        daemon=True,
    )
    manager = Manager(config, log_level=args.log_level)
    collector.start()
    manager.run(duration_sec=args.duration_sec)
    collector.join(timeout=2.0)

    metadata_paths = sorted((config.run_dir / "recordings" / "continuous").glob("*/metadata.jsonl"))
    metadata_lines = {str(path): len(path.read_text(encoding="utf-8").splitlines()) for path in metadata_paths}
    health = collected.get("last_health") or {}
    processes = health.get("processes") or {}
    recorder_ack = manager.control_state["recorder"]["last_mask_ack"]
    radar_ok = (processes.get("radar") or {}).get("restart_count", 0) == 0
    checks = {
        "recorder_init_ack": bool(manager.control_state["recorder"]["init_ack"]),
        "recorder_mask_ack": bool(recorder_ack and recorder_ack.get("success")),
        "manager_recording_true": bool(manager.control_state["recorder"]["recording"]),
        "metadata_jsonl": bool(metadata_lines) and all(count > 0 for count in metadata_lines.values()),
        "radar_not_restarted": radar_ok,
        "recorder_status_topic": "recorder/status" in collected.get("topics", set()),
    }
    print(f"run_dir={config.run_dir}")
    print(f"recorder_init_ack={manager.control_state['recorder']['init_ack']}")
    print(f"recorder_mask_ack={recorder_ack}")
    print(f"metadata_lines={metadata_lines}")
    print(f"checks={checks}")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
