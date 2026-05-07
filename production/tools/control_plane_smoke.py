#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import logging
import threading
import time
from pathlib import Path

import zmq

from production.manager.config_generator import generate_config
from production.manager.manager import Manager


def _set_tcp(endpoint: dict[str, dict[str, str]], name: str, port: int) -> None:
    endpoint[name]["bind"] = f"tcp://*:{port}"
    endpoint[name]["connect"] = f"tcp://127.0.0.1:{port}"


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


def _send_record_start(endpoint: str, delay_sec: float) -> None:
    time.sleep(delay_sec)
    ctx = zmq.Context.instance()
    sock = ctx.socket(zmq.PUB)
    sock.connect(endpoint)
    payload = json.dumps({"cmd": "record_start"})
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        sock.send_multipart([b"cmd/control", payload.encode("utf-8")])
        time.sleep(0.1)
    sock.close(linger=0)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Phase 3 control-plane smoke test on alternate ports")
    parser.add_argument("--runtime", default="runtime.yaml")
    parser.add_argument("--run-root", default="/tmp/radarsmonitor_phase3_smoke")
    parser.add_argument("--base-port", type=int, default=5757)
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
    for proc_cfg in config.runtime["processes"].values():
        proc_cfg["enabled"] = False

    sender = threading.Thread(
        target=_send_record_start,
        args=(config.endpoints["ui_commands_pub"]["connect"], 2.0),
        daemon=True,
    )
    sender.start()
    manager = Manager(config, log_level=args.log_level, start_control_stubs=True)
    manager.run(duration_sec=args.duration_sec)

    radar_ack = config.run_dir / "logs" / "radar_stub.log"
    recorder_ack = config.run_dir / "logs" / "recorder_stub.log"
    print(f"run_dir={config.run_dir}")
    print(f"radar_init_ack={manager.control_state['radar']['init_ack']}")
    print(f"recorder_init_ack={manager.control_state['recorder']['init_ack']}")
    print(f"recorder_mask_ack={manager.control_state['recorder']['last_mask_ack']}")
    print(f"radar_stub_log={radar_ack}")
    print(f"recorder_stub_log={recorder_ack}")
    ok = (
        manager.control_state["radar"]["init_ack"]
        and manager.control_state["recorder"]["init_ack"]
        and manager.control_state["recorder"]["last_mask_ack"]
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
