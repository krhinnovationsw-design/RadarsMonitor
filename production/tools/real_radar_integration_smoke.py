#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import logging
import sys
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
        if topic == "sys/health":
            out.setdefault("health", []).append(payload)
        elif topic.startswith("radar/"):
            out.setdefault("radar", []).append(payload)
    sock.close(linger=0)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Phase 7 real-radar integration smoke test on alternate ports")
    parser.add_argument("--runtime", default="runtime.yaml")
    parser.add_argument("--run-root", default="/tmp/radarsmonitor_phase7_smoke")
    parser.add_argument("--base-port", type=int, default=6857)
    parser.add_argument("--duration-sec", type=float, default=5.0)
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-8s %(name)s %(message)s",
    )
    config = generate_config(args.runtime, run_root=Path(args.run_root), profile="real", no_ui=True)
    _offset_endpoints(config.endpoints, args.base_port)
    config.runtime["endpoints"] = config.endpoints
    config.runtime.setdefault("processes", {}).setdefault("radar", {})["mode"] = "real"
    config.runtime.setdefault("radar", {})["binary"] = sys.executable
    config.runtime["radar"]["args"] = [
        "-m",
        "production.tools.fake_real_radar",
        "--pub-bind",
        "{pub_bind}",
        "--sub-connect",
        "{sub_connect}",
        "--tracks-bind",
        "{tracks_bind}",
        "--debug-bind",
        "{debug_bind}",
        "--config",
        "{config}",
        "--exit-after-sec",
        "2.0",
        "--log-level",
        args.log_level,
    ]

    collected: dict[str, Any] = {"topics": set(), "health": [], "radar": []}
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
    alive_after_radar_exit = any(
        ((health.get("processes") or {}).get("radar") or {}).get("state") == "exited"
        and ((health.get("processes") or {}).get("recorder") or {}).get("state") == "running"
        for health in collected.get("health", [])
    )
    radar_payloads = collected.get("radar", [])
    checks = {
        "radar_init_ack": bool((manager.control_state["radar"]["init_ack"] or {}).get("success")),
        "recorder_recording": bool(manager.control_state["recorder"]["recording"]),
        "protobuf_tracks_bridged": bool(radar_payloads) and (radar_payloads[-1].get("installment") == 2),
        "metadata_jsonl": bool(metadata_paths) and all(path.stat().st_size > 0 for path in metadata_paths),
        "recorder_alive_after_radar_exit": alive_after_radar_exit,
    }
    print(f"run_dir={config.run_dir}")
    print(f"topics={sorted(collected['topics'])}")
    print(f"radar_init_ack={manager.control_state['radar']['init_ack']}")
    print(f"recorder_state={manager.control_state['recorder']}")
    print(f"metadata_paths={[str(path) for path in metadata_paths]}")
    print(f"checks={checks}")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
