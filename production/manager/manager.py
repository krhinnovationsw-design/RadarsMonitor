#!/usr/bin/env python3
from __future__ import annotations

import argparse
import ctypes
import json
import logging
import os
import shlex
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import zmq

from production.common.zmq_proto import DecodedEnvelope, ZmqProtoComm
from production.manager.control_messages import (
    build_radar_init,
    build_radar_toggle,
    build_record_mask,
    build_recorder_init,
)
from production.manager.config_generator import GeneratedConfig, generate_config


LOG = logging.getLogger("radars.manager")
ROOT = Path(__file__).resolve().parents[2]


def _child_preexec() -> None:
    os.setsid()
    try:
        libc = ctypes.CDLL("libc.so.6")
        libc.prctl(1, signal.SIGTERM)
    except Exception:
        pass


@dataclass
class ManagedProcess:
    name: str
    command: list[str]
    log_path: Path
    enabled: bool = True
    proc: subprocess.Popen | None = None
    state: str = "configured"
    start_time: float = 0.0
    exit_code: int | None = None
    restart_count: int = 0
    last_state_change: float = field(default_factory=time.time)

    def start(self, env: dict[str, str]) -> None:
        if not self.enabled:
            self.state = "disabled"
            return
        if self.proc is not None and self.proc.poll() is None:
            self.state = "running"
            return
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        log_file = self.log_path.open("ab")
        self.proc = subprocess.Popen(
            self.command,
            cwd=str(ROOT),
            stdout=log_file,
            stderr=subprocess.STDOUT,
            env=env,
            preexec_fn=_child_preexec,
        )
        self.state = "running"
        self.start_time = time.time()
        self.exit_code = None
        self.last_state_change = self.start_time
        LOG.info("started %s pid=%s", self.name, self.proc.pid)

    def restart(self, env: dict[str, str]) -> None:
        if not self.enabled:
            self.state = "disabled"
            return
        self.terminate()
        self.restart_count += 1
        self.start(env)

    def poll(self) -> None:
        if self.proc is None or self.state != "running":
            return
        rc = self.proc.poll()
        if rc is None:
            return
        self.exit_code = int(rc)
        self.state = "exited"
        self.last_state_change = time.time()
        LOG.warning("%s exited rc=%s", self.name, rc)

    def terminate(self, timeout: float = 4.0) -> None:
        if self.proc is None or self.proc.poll() is not None:
            return
        LOG.info("terminating %s pid=%s", self.name, self.proc.pid)
        try:
            os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
        except ProcessLookupError:
            return
        except Exception:
            self.proc.terminate()
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            LOG.warning("killing %s pid=%s after %.1fs", self.name, self.proc.pid, timeout)
            try:
                os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
            except ProcessLookupError:
                return
            except Exception:
                self.proc.kill()
            self.proc.wait(timeout=timeout)
        self.poll()

    def health(self, now: float) -> dict[str, Any]:
        pid = self.proc.pid if self.proc is not None and self.proc.poll() is None else None
        uptime = max(0.0, now - self.start_time) if self.start_time else 0.0
        return {
            "state": self.state,
            "pid": pid,
            "uptime_sec": round(uptime, 2),
            "exit_code": self.exit_code,
            "restart_count": self.restart_count,
            "last_state_change_ns": int(self.last_state_change * 1_000_000_000),
        }


class Manager:
    def __init__(
        self,
        config: GeneratedConfig,
        log_level: str = "INFO",
        start_control_stubs: bool = False,
        simulate_radar: bool = False,
    ) -> None:
        self.config = config
        self.log_level = log_level
        self.start_control_stubs = start_control_stubs
        self.simulate_radar = simulate_radar
        self.running = True
        self.ctx = zmq.Context.instance()
        self.telemetry_pub = self.ctx.socket(zmq.PUB)
        self.telemetry_pub.bind(config.endpoints["ui_telemetry_pub"]["bind"])
        self.cmd_sub = self.ctx.socket(zmq.SUB)
        self.cmd_sub.bind(config.endpoints["ui_commands_pub"]["bind"])
        self.cmd_sub.setsockopt(zmq.SUBSCRIBE, b"cmd/")
        self.inference_control_pub = self.ctx.socket(zmq.PUB)
        self.inference_control_pub.bind(config.endpoints["manager_to_inference"]["bind"])
        self.sim_sub = self.ctx.socket(zmq.SUB)
        self.sim_sub.setsockopt(zmq.SUBSCRIBE, b"")
        self.sim_sub.bind(config.endpoints.get("telemetry_ingress", {"bind": "tcp://*:5657"})["bind"])
        self.radar_control = ZmqProtoComm(
            pub_bind=config.endpoints["manager_to_radar"]["bind"],
            sub_connect=config.endpoints["radar_to_manager"]["connect"],
            context=self.ctx,
        )
        self.radar_control.subscribe_many(("radar_init_client_req", "radar_init_res", "heartbeat_pong"))
        self.recorder_control = ZmqProtoComm(
            pub_bind=config.endpoints["manager_to_recorder"]["bind"],
            sub_connect=config.endpoints["recorder_to_manager"]["connect"],
            context=self.ctx,
        )
        self.recorder_control.subscribe_many(
            ("recorder_init_client_req", "recorder_init_res", "recorder_record_mask_res", "heartbeat_pong")
        )
        self.processes = self._build_processes()
        self._last_health = 0.0
        self._shutdown_done = False
        self.child_status: dict[str, dict[str, Any]] = {}
        self.control_state: dict[str, Any] = {
            "radar": {"init_requested": False, "init_ack": None, "last_heartbeat_ns": None},
            "recorder": {"init_requested": False, "init_ack": None, "last_heartbeat_ns": None, "recording": False, "last_mask_ack": None},
        }
        recorder_cfg = config.runtime.get("recorder") or {}
        if not isinstance(recorder_cfg, dict):
            recorder_cfg = {}
        self.recorder_always_on = bool(recorder_cfg.get("always_on", True))
        self.recorder_allow_manual_control = bool(recorder_cfg.get("allow_manual_control", False))
        self.child_env = self._child_env()

    def _child_env(self) -> dict[str, str]:
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["RADARSMONITOR_RUN_DIR"] = str(self.config.run_dir)
        env["RADARSMONITOR_RUNTIME"] = str(self.config.runtime_path)
        return env

    def _build_processes(self) -> dict[str, ManagedProcess]:
        processes_cfg = self.config.runtime.get("processes") or {}
        def enabled(name: str, default: bool = True) -> bool:
            cfg = processes_cfg.get(name) or {}
            return bool(cfg.get("enabled", default))

        def process_mode(name: str, default: str = "sim") -> str:
            cfg = processes_cfg.get(name) or {}
            if name == "radar" and self.simulate_radar:
                return "sim"
            return str(cfg.get("mode", default)).lower()

        def list_args(value: Any) -> list[str]:
            if value is None:
                return []
            if isinstance(value, list):
                return [str(item) for item in value]
            return shlex.split(str(value))

        def radar_command() -> list[str]:
            radar_cfg = self.config.runtime.get("radar") or {}
            if not isinstance(radar_cfg, dict):
                radar_cfg = {}
            if process_mode("radar") == "sim":
                return [
                    sys.executable,
                    "-m",
                    "production.radar.radar_process",
                    "--simulate",
                    "--endpoint",
                    ingress,
                    "--connect",
                    "--log-level",
                    self.log_level,
                ]

            binary = radar_cfg.get("binary") or radar_cfg.get("binary_path") or (processes_cfg.get("radar") or {}).get("binary")
            if not binary:
                LOG.warning("radar process is real but no radar.binary/binary_path is configured")
                binary = ""
            path = Path(str(binary)) if binary else Path("")
            if binary and not path.is_absolute():
                path = ROOT / path

            placeholders = {
                "pub_bind": self.config.endpoints["radar_to_manager"]["bind"],
                "sub_connect": self.config.endpoints["manager_to_radar"]["connect"],
                "tracks_bind": self.config.endpoints["radar_tracks"]["bind"],
                "debug_bind": self.config.endpoints["radar_debug"]["bind"],
                "config": str(self.config.car_stream_path),
            }
            configured_args = list_args(radar_cfg.get("args") or (processes_cfg.get("radar") or {}).get("args"))
            if configured_args:
                binary_args = [arg.format(**placeholders) for arg in configured_args]
            else:
                binary_args = [
                    "--pub-bind",
                    placeholders["pub_bind"],
                    "--sub-connect",
                    placeholders["sub_connect"],
                    "--tracks-bind",
                    placeholders["tracks_bind"],
                    "--debug-bind",
                    placeholders["debug_bind"],
                    "--config",
                    placeholders["config"],
                ]

            command = [
                sys.executable,
                "-m",
                "production.radar.radar_process",
                "--binary",
                str(path),
                "--log-level",
                self.log_level,
            ]
            for arg in binary_args:
                command.append(f"--binary-arg={arg}")
            return command

        def recorder_command() -> list[str]:
            recorder_cfg = self.config.runtime.get("recorder") or {}
            if not isinstance(recorder_cfg, dict):
                recorder_cfg = {}
            binary = recorder_cfg.get("binary") or recorder_cfg.get("binary_path")
            if process_mode("recorder") == "real" and binary:
                path = Path(str(binary))
                if not path.is_absolute():
                    path = ROOT / path
                if path.exists():
                    return [
                        str(path),
                        "--pub-bind",
                        self.config.endpoints["recorder_to_manager"]["bind"],
                        "--sub-connect",
                        self.config.endpoints["manager_to_recorder"]["connect"],
                    ]
                LOG.warning("recorder binary configured but not found: %s; using Python simulator", path)
            return [
                sys.executable,
                "-m",
                "production.recorder.recorder_process",
                "--simulate",
                "--endpoint",
                ingress,
                "--connect",
                "--pub-bind",
                self.config.endpoints["recorder_to_manager"]["bind"],
                "--sub-connect",
                self.config.endpoints["manager_to_recorder"]["connect"],
                "--log-level",
                self.log_level,
            ]

        def inference_command() -> list[str]:
            inference_cfg = self.config.runtime.get("inference") or {}
            if not isinstance(inference_cfg, dict):
                inference_cfg = {}
            proc_cfg = processes_cfg.get("inference") or {}
            mode = process_mode("inference")
            binary = inference_cfg.get("binary") or inference_cfg.get("binary_path") or proc_cfg.get("binary")
            placeholders = {
                "telemetry": ingress,
                "vis_bind": self.config.endpoints["vis_detections"]["bind"],
                "vis_connect": self.config.endpoints["vis_detections"]["connect"],
                "config": str(self.config.process_configs["inference"]),
                "runtime": str(self.config.runtime_path),
            }
            command = [
                sys.executable,
                "-m",
                "production.inference.inference_process",
                "--endpoint",
                ingress,
                "--connect",
                "--config",
                str(self.config.process_configs["inference"]),
                "--vis-bind",
                self.config.endpoints["vis_detections"]["bind"],
                "--control-connect",
                self.config.endpoints["manager_to_inference"]["connect"],
                "--log-level",
                self.log_level,
            ]
            rtsp_modes = {"real", "deepstream", "deepstream_rtsp", "rtsp", "annotated_rtsp"}
            binary_modes = {"external", "binary"}
            if mode in binary_modes and binary:
                path = Path(str(binary))
                if not path.is_absolute():
                    path = ROOT / path
                binary_args = [
                    arg.format(**placeholders)
                    for arg in list_args(inference_cfg.get("args") or proc_cfg.get("args"))
                ]
                if path.exists():
                    command.extend(["--binary", str(path)])
                    for arg in binary_args:
                        command.append(f"--binary-arg={arg}")
                    return command
                LOG.warning("inference binary configured but not found: %s; using Python simulator", path)
            elif mode in binary_modes:
                LOG.warning("inference process is external but no valid inference.binary/binary_path is configured; using Python simulator")
            elif mode in rtsp_modes:
                command.append("--deepstream-rtsp")
                return command
            command.append("--simulate")
            return command

        def ui_max_holes() -> int:
            video_cfg = self.config.runtime.get("video_holes") or {}
            if not isinstance(video_cfg, dict):
                video_cfg = {}
            return int(video_cfg.get("max_holes", 8))

        ingress = self.config.endpoints.get("telemetry_ingress", {"connect": "tcp://127.0.0.1:5657"})["connect"]
        sim_enabled = enabled("sim_telemetry", False)
        ui_enabled = enabled("ui", True)
        children = {
            "sim_telemetry": ManagedProcess(
                name="sim_telemetry",
                command=[
                    sys.executable,
                    str(ROOT / "production" / "sim" / "sim_server.py"),
                    "--endpoint",
                    ingress,
                    "--connect",
                    "--log-level",
                    self.log_level,
                ],
                log_path=self.config.run_dir / "logs" / "sim_telemetry.log",
                enabled=sim_enabled,
            ),
            "radar": ManagedProcess(
                name="radar",
                command=radar_command(),
                log_path=self.config.run_dir / "logs" / "radar.log",
                enabled=enabled("radar", True),
            ),
            "radar_bridge": ManagedProcess(
                name="radar_bridge",
                command=[
                    sys.executable,
                    "-m",
                    "production.bridge.protobuf_to_ui_json",
                    "--radar-tracks",
                    self.config.endpoints["radar_tracks"]["connect"],
                    "--telemetry",
                    ingress,
                    "--log-level",
                    self.log_level,
                ],
                log_path=self.config.run_dir / "logs" / "radar_bridge.log",
                enabled=enabled("radar_bridge", True),
            ),
            "motion": ManagedProcess(
                name="motion",
                command=[
                    sys.executable,
                    "-m",
                    "production.motion.motion_process",
                    "--simulate",
                    "--endpoint",
                    ingress,
                    "--connect",
                    "--log-level",
                    self.log_level,
                ],
                log_path=self.config.run_dir / "logs" / "motion.log",
                enabled=enabled("motion", True),
            ),
            "inference": ManagedProcess(
                name="inference",
                command=inference_command(),
                log_path=self.config.run_dir / "logs" / "inference.log",
                enabled=enabled("inference", True),
            ),
            "recorder": ManagedProcess(
                name="recorder",
                command=recorder_command(),
                log_path=self.config.run_dir / "logs" / "recorder.log",
                enabled=enabled("recorder", True),
            ),
            "gpio": ManagedProcess(
                name="gpio",
                command=[
                    sys.executable,
                    "-m",
                    "production.gpio.gpio_extender_process",
                    "--stub",
                    "--endpoint",
                    ingress,
                    "--connect",
                    "--log-level",
                    self.log_level,
                ],
                log_path=self.config.run_dir / "logs" / "gpio.log",
                enabled=enabled("gpio", True),
            ),
            "ui": ManagedProcess(
                name="ui",
                command=[
                    sys.executable,
                    str(ROOT / "run_tactical_ui_video_holes_v1.py"),
                    "--runtime",
                    str(self.config.runtime_path),
                    "--max-holes",
                    str(ui_max_holes()),
                    "--log-level",
                    self.log_level,
                ],
                log_path=self.config.run_dir / "logs" / "ui.log",
                enabled=ui_enabled,
            ),
        }
        if self.start_control_stubs:
            children["radar_stub"] = ManagedProcess(
                name="radar_stub",
                command=[
                    sys.executable,
                    "-m",
                    "production.tools.control_stub_child",
                    "--kind",
                    "radar",
                    "--pub-bind",
                    self.config.endpoints["radar_to_manager"]["bind"],
                    "--sub-connect",
                    self.config.endpoints["manager_to_radar"]["connect"],
                    "--log-level",
                    self.log_level,
                ],
                log_path=self.config.run_dir / "logs" / "radar_stub.log",
                enabled=True,
            )
            children["recorder_stub"] = ManagedProcess(
                name="recorder_stub",
                command=[
                    sys.executable,
                    "-m",
                    "production.tools.control_stub_child",
                    "--kind",
                    "recorder",
                    "--pub-bind",
                    self.config.endpoints["recorder_to_manager"]["bind"],
                    "--sub-connect",
                    self.config.endpoints["manager_to_recorder"]["connect"],
                    "--log-level",
                    self.log_level,
                ],
                log_path=self.config.run_dir / "logs" / "recorder_stub.log",
                enabled=True,
            )
        return children

    def start_children(self) -> None:
        for child in self.processes.values():
            child.start(self.child_env)

    def publish(self, topic: str, payload: dict[str, Any]) -> None:
        payload.setdefault("ts_ns", time.time_ns())
        self.telemetry_pub.send_multipart(
            [topic.encode("utf-8"), json.dumps(payload, separators=(",", ":")).encode("utf-8")]
        )

    def _process_sim_messages(self) -> None:
        while True:
            try:
                frames = self.sim_sub.recv_multipart(flags=zmq.NOBLOCK)
            except zmq.Again:
                return
            if len(frames) < 2:
                continue
            topic = frames[0].decode("utf-8", errors="replace")
            if topic == "process/status":
                try:
                    payload = json.loads(frames[1].decode("utf-8"))
                except json.JSONDecodeError:
                    LOG.warning("dropping invalid child status payload")
                    continue
                name = str(payload.get("name", payload.get("process", "unknown")))
                payload["last_seen_ns"] = time.time_ns()
                self.child_status[name] = payload
                continue
            if topic == "sys/health":
                continue
            self.telemetry_pub.send_multipart(frames)

    def _process_ui_commands(self) -> None:
        while True:
            try:
                frames = self.cmd_sub.recv_multipart(flags=zmq.NOBLOCK)
            except zmq.Again:
                return
            if len(frames) < 2:
                continue
            try:
                payload = json.loads(frames[1].decode("utf-8"))
            except json.JSONDecodeError:
                LOG.warning("dropping invalid UI command payload")
                continue
            self._handle_ui_command(payload)

    def _handle_ui_command(self, payload: dict[str, Any]) -> None:
        cmd = str(payload.get("cmd", ""))
        LOG.info("UI command %s %s", cmd, payload)
        if cmd in ("recorder_start", "recording_start", "start_recording", "record_start"):
            self._send_record_mask(enable=True, reason="operator_start")
        elif cmd in ("recorder_stop", "recording_stop", "stop_recording", "record_stop"):
            if self.recorder_allow_manual_control:
                self._send_record_mask(enable=False, reason="operator_stop")
            else:
                self.publish("sys/event", {"type": "recorder_stop_ignored", "reason": "recorder_always_on"})
        elif cmd in ("enable_installment", "disable_installment", "set_channel_enabled"):
            installment = int(payload.get("installment", payload.get("r_id", 0)))
            enabled = bool(payload.get("enabled", cmd.startswith("enable")))
            self.radar_control.send(build_radar_toggle(installment, enabled))
            self.publish("sys/event", {"type": "radar_toggle_sent", "installment": installment, "enabled": enabled})
        elif cmd in ("disable_sector", "enable_sector"):
            corner = int(payload.get("corner", payload.get("sector", 0)))
            enabled = cmd.startswith("enable")
            for installment in (corner * 2, corner * 2 + 1):
                self.radar_control.send(build_radar_toggle(installment, enabled))
            self.publish("sys/event", {"type": "radar_sector_toggle_sent", "corner": corner, "enabled": enabled})
        elif cmd in ("video_active_streams", "set_active_video_streams"):
            stream_ids = payload.get("stream_ids", [])
            if isinstance(stream_ids, list):
                try:
                    clean_ids = []
                    for stream_id in stream_ids:
                        clean_id = int(stream_id)
                        if clean_id not in clean_ids:
                            clean_ids.append(clean_id)
                except Exception:
                    LOG.warning("invalid video_active_streams payload: %s", payload)
                    return
                windows = payload.get("windows", [])
                if not isinstance(windows, list):
                    windows = []
                message = {"cmd": "video_active_streams", "stream_ids": clean_ids, "windows": windows}
                LOG.info("forwarding video_active_streams streams=%s windows=%d", clean_ids, len(windows))
                self.inference_control_pub.send_multipart(
                    [b"cmd/inference", json.dumps(message, separators=(",", ":")).encode("utf-8")]
                )
                self.publish("sys/event", {"type": "video_active_streams", "stream_ids": clean_ids})
        elif cmd in ("start_process", "manager_start_process", "process_start"):
            self._handle_process_lifecycle(payload, action="start")
        elif cmd in ("stop_process", "manager_stop_process", "process_stop"):
            self._handle_process_lifecycle(payload, action="stop")
        elif cmd in ("restart_process", "manager_restart_process", "process_restart"):
            self._handle_process_lifecycle(payload, action="restart")

    def _process_name_from_command(self, payload: dict[str, Any]) -> str:
        return str(payload.get("process", payload.get("name", payload.get("child", "")))).strip()

    def _handle_process_lifecycle(self, payload: dict[str, Any], *, action: str) -> None:
        name = self._process_name_from_command(payload)
        child = self.processes.get(name)
        if child is None:
            self.publish("sys/event", {"type": "process_lifecycle_rejected", "action": action, "process": name, "reason": "unknown_process"})
            return
        if not child.enabled:
            self.publish("sys/event", {"type": "process_lifecycle_rejected", "action": action, "process": name, "reason": "disabled_process"})
            return
        if action == "start":
            child.start(self.child_env)
        elif action == "stop":
            child.terminate()
        elif action == "restart":
            child.restart(self.child_env)
        else:
            self.publish("sys/event", {"type": "process_lifecycle_rejected", "action": action, "process": name, "reason": "unknown_action"})
            return
        self.publish(
            "sys/event",
            {
                "type": "process_lifecycle",
                "action": action,
                "process": name,
                "state": child.state,
                "restart_count": child.restart_count,
            },
        )

    def _send_record_mask(self, enable: bool, reason: str = "rolling") -> None:
        event_dir = self.config.run_dir / "recordings" / ("continuous" if enable else "stopped")
        self.recorder_control.send(build_record_mask(event_dir, enable=enable))
        self.control_state["recorder"]["recording"] = enable
        self.publish("sys/event", {"type": "recorder_record_mask_sent", "recording": enable, "dir": str(event_dir), "reason": reason})

    def _ensure_rolling_recorder(self) -> None:
        if not self.recorder_always_on:
            return
        if self.control_state["recorder"]["recording"]:
            return
        init_ack = self.control_state["recorder"]["init_ack"] or {}
        if init_ack.get("success"):
            self._send_record_mask(enable=True, reason="always_on_startup")

    def _process_control_messages(self) -> None:
        self.radar_control.drain(self._handle_radar_control)
        self.recorder_control.drain(self._handle_recorder_control)

    def _handle_radar_control(self, envelope: DecodedEnvelope) -> None:
        case = envelope.payload_case
        LOG.info("radar control %s", case)
        if case == "radar_init_client_req":
            self.control_state["radar"]["init_requested"] = True
            self.radar_control.send(build_radar_init(self.config.runtime, self.config.endpoints))
        elif case == "radar_init_res":
            response = envelope.message.radar_init_res
            self.control_state["radar"]["init_ack"] = {"success": bool(response.success), "error_msg": response.error_msg}
        elif case == "heartbeat_pong":
            self.control_state["radar"]["last_heartbeat_ns"] = time.time_ns()

    def _handle_recorder_control(self, envelope: DecodedEnvelope) -> None:
        case = envelope.payload_case
        LOG.info("recorder control %s", case)
        if case == "recorder_init_client_req":
            self.control_state["recorder"]["init_requested"] = True
            self.recorder_control.send(build_recorder_init(self.config.runtime, self.config.endpoints))
        elif case == "recorder_init_res":
            response = envelope.message.recorder_init_res
            self.control_state["recorder"]["init_ack"] = {"success": bool(response.success), "error_msg": response.error_msg}
            self._ensure_rolling_recorder()
        elif case == "recorder_record_mask_res":
            response = envelope.message.recorder_record_mask_res
            self.control_state["recorder"]["last_mask_ack"] = {"success": bool(response.success), "error_msg": response.error_msg}
        elif case == "heartbeat_pong":
            self.control_state["recorder"]["last_heartbeat_ns"] = time.time_ns()

    def _publish_health(self) -> None:
        now = time.time()
        process_health = {name: proc.health(now) for name, proc in self.processes.items()}
        degraded = any(item["state"] == "exited" for item in process_health.values())
        self.publish(
            "sys/health",
            {
                "schema": "radarsmonitor.sys.health.v1",
                "cpu_pct": 18,
                "gpu_pct": 42,
                "temp_ext_c": 39,
                "temp_soc_c": 51,
                "disk_used_pct": 22,
                "manager": {
                    "state": "degraded" if degraded else "running",
                    "pid": os.getpid(),
                    "run_dir": str(self.config.run_dir),
                },
                "recording": bool(self.control_state["recorder"]["recording"]),
                "processes": process_health,
                "child_status": self.child_status,
                "control": self.control_state,
            },
        )

    def run(self, duration_sec: float | None = None) -> int:
        self.start_children()
        started = time.monotonic()
        time.sleep(0.35)
        while self.running:
            for child in self.processes.values():
                child.poll()
            self._process_sim_messages()
            self._process_ui_commands()
            self._process_control_messages()
            if time.monotonic() - self._last_health >= 1.0:
                self._last_health = time.monotonic()
                self._publish_health()
            if duration_sec is not None and (time.monotonic() - started) >= duration_sec:
                LOG.info("duration reached, shutting down")
                self.running = False
            time.sleep(0.05)
        self.shutdown()
        return 0

    def shutdown(self) -> None:
        if self._shutdown_done:
            return
        self._shutdown_done = True
        self.running = False
        for child in reversed(list(self.processes.values())):
            child.terminate()
        self.telemetry_pub.close(linger=0)
        self.cmd_sub.close(linger=0)
        self.inference_control_pub.close(linger=0)
        self.sim_sub.close(linger=0)
        self.radar_control.close()
        self.recorder_control.close()


def _configure_logging(run_dir: Path | None, log_level: str) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if run_dir is not None:
        log_path = run_dir / "logs" / "manager.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_path, encoding="utf-8"))
    logging.basicConfig(
        level=getattr(logging, log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-8s %(name)s %(message)s",
        handlers=handlers,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="RadarsMonitor production manager")
    parser.add_argument("--runtime", default="runtime.yaml")
    parser.add_argument("--profile", default=None)
    parser.add_argument("--run-root", default="runs")
    parser.add_argument("--no-ui", action="store_true", help="generate UI config but do not start the tactical UI")
    parser.add_argument("--no-children", action="store_true", help="generate the run directory and publish manager health only")
    parser.add_argument("--start-control-stubs", action="store_true", help="start protobuf radar/recorder stub children for Phase 3 testing")
    parser.add_argument("--simulate-radar", action="store_true", help="force the Python radar simulator even when the selected profile uses a real radar process")
    parser.add_argument("--generate-only", action="store_true", help="write generated configs and exit")
    parser.add_argument("--duration-sec", type=float, default=None, help="stop automatically after N seconds")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()

    config = generate_config(args.runtime, run_root=args.run_root, profile=args.profile, no_ui=args.no_ui)
    _configure_logging(config.run_dir, args.log_level)
    LOG.info("generated run directory: %s", config.run_dir)
    LOG.info("generated runtime: %s", config.runtime_path)
    LOG.info("generated car_stream config: %s", config.car_stream_path)

    if args.generate_only:
        print(config.run_dir)
        return 0

    if args.no_children:
        for proc_cfg in config.runtime["processes"].values():
            proc_cfg["enabled"] = False

    manager = Manager(
        config,
        log_level=args.log_level,
        start_control_stubs=args.start_control_stubs,
        simulate_radar=args.simulate_radar,
    )

    def stop(*_: object) -> None:
        manager.running = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        return manager.run(duration_sec=args.duration_sec)
    finally:
        manager.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
