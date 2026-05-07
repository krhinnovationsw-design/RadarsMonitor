#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import logging
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import zmq

from production.manager.config_generator import GeneratedConfig, generate_config
from production.manager.manager import Manager


LOG = logging.getLogger("radars.phase9_smoke")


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
        elif topic == "sys/event":
            out.setdefault("events", []).append(payload)
        elif topic == "video/health":
            out.setdefault("video_health", []).append(payload)
        elif topic.startswith("radar/"):
            out.setdefault("radar", []).append(payload)
        elif topic == "recorder/status":
            out.setdefault("recorder_status", []).append(payload)
    sock.close(linger=0)


def _send_command(endpoint: str, payload: dict[str, Any]) -> None:
    ctx = zmq.Context.instance()
    sock = ctx.socket(zmq.PUB)
    sock.connect(endpoint)
    time.sleep(0.2)
    encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    sock.send_multipart([b"cmd/manager", encoded])
    sock.close(linger=0)


def _set_process_mode(config: GeneratedConfig, name: str, mode: str, *, enabled: bool = True) -> None:
    config.runtime.setdefault("processes", {}).setdefault(name, {})["mode"] = mode
    config.runtime["processes"][name]["enabled"] = enabled


def _use_fake_real_radar(config: GeneratedConfig, *, exit_after_sec: float = 0.0, log_level: str = "INFO") -> None:
    _set_process_mode(config, "radar", "real")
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
        str(exit_after_sec),
        "--log-level",
        log_level,
    ]


def _use_external_sim_inference(config: GeneratedConfig, *, log_level: str = "INFO") -> None:
    _set_process_mode(config, "inference", "external")
    config.runtime.setdefault("inference", {})["binary"] = sys.executable
    config.runtime["inference"]["args"] = [
        "-m",
        "production.inference.inference_process",
        "--simulate",
        "--endpoint",
        "{telemetry}",
        "--connect",
        "--config",
        "{config}",
        "--vis-bind",
        "{vis_bind}",
        "--log-level",
        log_level,
    ]


def _use_deepstream_inference(config: GeneratedConfig) -> None:
    _set_process_mode(config, "inference", "deepstream_rtsp")


def _process_state_seen(collected: dict[str, Any], process: str, state: str) -> bool:
    for health in collected.get("health", []):
        proc = ((health.get("processes") or {}).get(process) or {})
        if proc.get("state") == state:
            return True
    return False


def _process_running_while(collected: dict[str, Any], process: str, peer: str) -> bool:
    for health in collected.get("health", []):
        processes = health.get("processes") or {}
        proc = (processes.get(process) or {}).get("state")
        peer_state = (processes.get(peer) or {}).get("state")
        if proc == "exited" and peer_state == "running":
            return True
    return False


def _shutdown_clean(manager: Manager) -> bool:
    return all(child.proc is None or child.proc.poll() is not None for child in manager.processes.values())


def _metadata_lines(config: GeneratedConfig) -> dict[str, int]:
    metadata_paths = sorted((config.run_dir / "recordings" / "continuous").glob("*/metadata.jsonl"))
    return {
        str(path): len(path.read_text(encoding="utf-8").splitlines())
        for path in metadata_paths
        if path.exists()
    }


@dataclass(frozen=True)
class ScenarioResult:
    name: str
    run_dir: Path
    checks: dict[str, bool]
    topics: list[str]

    @property
    def ok(self) -> bool:
        return all(self.checks.values())


def _run_scenario(
    *,
    name: str,
    runtime: str,
    run_root: Path,
    base_port: int,
    duration_sec: float,
    log_level: str,
    include_ui: bool,
    configure: Callable[[GeneratedConfig], None],
    schedule: Callable[[Manager, GeneratedConfig], list[threading.Timer]] | None,
    checks: Callable[[Manager, GeneratedConfig, dict[str, Any]], dict[str, bool]],
) -> ScenarioResult:
    config = generate_config(runtime, run_root=run_root / name, no_ui=not include_ui)
    _offset_endpoints(config.endpoints, base_port)
    config.runtime["endpoints"] = config.endpoints
    configure(config)

    collected: dict[str, Any] = {"topics": set(), "health": [], "events": [], "video_health": [], "radar": []}
    collector = threading.Thread(
        target=_collect,
        args=(config.endpoints["ui_telemetry_pub"]["connect"], duration_sec + 1.5, collected),
        daemon=True,
    )
    manager = Manager(config, log_level=log_level)
    timers = schedule(manager, config) if schedule else []
    collector.start()
    for timer in timers:
        timer.start()
    try:
        manager.run(duration_sec=duration_sec)
    finally:
        for timer in timers:
            timer.cancel()
        manager.shutdown()
    collector.join(timeout=2.0)

    result_checks = checks(manager, config, collected)
    result = ScenarioResult(
        name=name,
        run_dir=config.run_dir,
        checks=result_checks,
        topics=sorted(collected.get("topics", set())),
    )
    LOG.info("%s checks=%s", name, result_checks)
    return result


def _schedule_stop_restart_inference(_manager: Manager, config: GeneratedConfig) -> list[threading.Timer]:
    endpoint = config.endpoints["ui_commands_pub"]["connect"]
    return [
        threading.Timer(1.8, _send_command, args=(endpoint, {"cmd": "stop_process", "process": "inference"})),
        threading.Timer(3.0, _send_command, args=(endpoint, {"cmd": "restart_process", "process": "inference"})),
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Phase 9 final mixed-profile smoke tests on alternate ports")
    parser.add_argument("--runtime", default="runtime.yaml")
    parser.add_argument("--run-root", default="/tmp/radarsmonitor_phase9_smoke")
    parser.add_argument("--base-port", type=int, default=7457)
    parser.add_argument("--duration-sec", type=float, default=6.5)
    parser.add_argument("--include-ui", action="store_true", help="start the real Qt UI in the UI scenario")
    parser.add_argument(
        "--real-inference-mode",
        choices=("external-sim", "deepstream-rtsp"),
        default="external-sim",
        help="how to exercise the real-inference scenario",
    )
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-8s %(name)s %(message)s",
    )

    run_root = Path(args.run_root)
    scenarios: list[ScenarioResult] = []

    scenarios.append(
        _run_scenario(
            name="all_sim_restart_shutdown",
            runtime=args.runtime,
            run_root=run_root,
            base_port=args.base_port,
            duration_sec=args.duration_sec,
            log_level=args.log_level,
            include_ui=False,
            configure=lambda config: None,
            schedule=_schedule_stop_restart_inference,
            checks=lambda manager, config, collected: {
                "radar_topic": any(topic.startswith("radar/") for topic in collected.get("topics", set())),
                "motion_topic": "motion/state" in collected.get("topics", set()),
                "video_health_topic": "video/health" in collected.get("topics", set()),
                "detections_topic": any(topic.startswith("cam/") or topic.startswith("ir/") for topic in collected.get("topics", set())),
                "recorder_status_topic": "recorder/status" in collected.get("topics", set()),
                "recorder_metadata": bool(_metadata_lines(config)) and all(count > 0 for count in _metadata_lines(config).values()),
                "manager_degraded_while_inference_stopped": _process_running_while(collected, "inference", "radar"),
                "inference_restarted": manager.processes["inference"].restart_count >= 1,
                "lifecycle_event": any(event.get("type") == "process_lifecycle" and event.get("process") == "inference" for event in collected.get("events", [])),
                "shutdown_clean": _shutdown_clean(manager),
            },
        )
    )

    scenarios.append(
        _run_scenario(
            name="real_ui_sim_radar_sim_inference",
            runtime=args.runtime,
            run_root=run_root,
            base_port=args.base_port + 100,
            duration_sec=max(4.0, args.duration_sec - 1.5),
            log_level=args.log_level,
            include_ui=bool(args.include_ui),
            configure=lambda config: None,
            schedule=None,
            checks=lambda manager, _config, collected: {
                "radar_topic": any(topic.startswith("radar/") for topic in collected.get("topics", set())),
                "video_health_topic": "video/health" in collected.get("topics", set()),
                "ui_started_or_headless": _process_state_seen(collected, "ui", "running") if args.include_ui else manager.processes["ui"].state == "disabled",
                "shutdown_clean": _shutdown_clean(manager),
            },
        )
    )

    scenarios.append(
        _run_scenario(
            name="real_radar_sim_inference",
            runtime=args.runtime,
            run_root=run_root,
            base_port=args.base_port + 200,
            duration_sec=max(5.0, args.duration_sec - 0.5),
            log_level=args.log_level,
            include_ui=False,
            configure=lambda config: _use_fake_real_radar(config, exit_after_sec=0.0, log_level=args.log_level),
            schedule=None,
            checks=lambda manager, _config, collected: {
                "radar_init_ack": bool((manager.control_state["radar"]["init_ack"] or {}).get("success")),
                "protobuf_tracks_bridged": bool(collected.get("radar")) and collected["radar"][-1].get("installment") == 2,
                "sim_inference_video_health": "video/health" in collected.get("topics", set()),
                "shutdown_clean": _shutdown_clean(manager),
            },
        )
    )

    def configure_real_inference(config: GeneratedConfig) -> None:
        if args.real_inference_mode == "deepstream-rtsp":
            _use_deepstream_inference(config)
        else:
            _use_external_sim_inference(config, log_level=args.log_level)

    scenarios.append(
        _run_scenario(
            name="real_inference_sim_radar",
            runtime=args.runtime,
            run_root=run_root,
            base_port=args.base_port + 300,
            duration_sec=max(5.0, args.duration_sec - 0.5),
            log_level=args.log_level,
            include_ui=False,
            configure=configure_real_inference,
            schedule=None,
            checks=lambda manager, _config, collected: {
                "sim_radar_topic": any(topic.startswith("radar/") for topic in collected.get("topics", set())),
                "real_inference_process_seen": _process_state_seen(collected, "inference", "running"),
                "video_health_topic": "video/health" in collected.get("topics", set()),
                "shutdown_clean": _shutdown_clean(manager),
            },
        )
    )

    print(f"run_root={run_root}")
    for result in scenarios:
        status = "PASS" if result.ok else "FAIL"
        print(f"[{status}] {result.name}")
        print(f"  run_dir={result.run_dir}")
        print(f"  topics={result.topics}")
        print(f"  checks={result.checks}")

    return 0 if all(result.ok for result in scenarios) else 1


if __name__ == "__main__":
    raise SystemExit(main())
