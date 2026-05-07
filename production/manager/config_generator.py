from __future__ import annotations

import copy
import json
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from production.inference.deepstream_config_builder import (
    build_inference_process_config,
)
from production.manager.endpoint_map import assert_valid_endpoint_map, endpoints_as_dict


DEFAULT_PROCESSES: dict[str, dict[str, Any]] = {
    "sim_telemetry": {"enabled": False, "mode": "legacy"},
    "radar": {"enabled": True, "mode": "sim"},
    "radar_bridge": {"enabled": True, "mode": "protobuf_to_json"},
    "motion": {"enabled": True, "mode": "sim"},
    "inference": {"enabled": True, "mode": "sim"},
    "recorder": {"enabled": True, "mode": "sim"},
    "gpio": {"enabled": True, "mode": "stub"},
    "ui": {"enabled": True},
}

DEFAULT_RADAR_SCOPE: dict[str, Any] = {
    "schema": "radarsmonitor.installation.radar_scope.v1",
    "max_range_m": 50.0,
    "inner_coverage_radius_m": 27.0,
    "no_detect_axes_deg": [0.0, 90.0, 180.0, 270.0],
    "no_detect_width_deg": 12.0,
    "inner_blind_width_deg": 15.0,
    "outer_panel_width_deg": 54.0,
    "sector_label_radius_m": 53.5,
    "radar_fov_deg": 75.0,
    "day_fov_deg": 65.0,
    "ir_fov_deg": 48.0,
    "sector_centers_deg": [120.0, 160.0, 20.0, 60.0, 200.0, 240.0, 300.0, 340.0],
    "sector_labels": ["FL-A", "FL-B", "FR-A", "FR-B", "RL-A", "RL-B", "RR-A", "RR-B"],
    "colors_by_corner": ["#00BCD4", "#00D97A", "#EDA800", "#6E28E0"],
    "panel_color": "#1C6DFF",
    "inner_color": "#7A4CFF",
    "blind_color": "#821D2D",
}


@dataclass(frozen=True)
class GeneratedConfig:
    runtime_path: Path
    run_dir: Path
    runtime: dict[str, Any]
    endpoints: dict[str, dict[str, str]]
    process_configs: dict[str, Path]
    car_stream_path: Path
    manifest_path: Path


def load_runtime(runtime_path: str | Path) -> dict[str, Any]:
    path = Path(runtime_path)
    data = yaml.safe_load(path.read_text()) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a YAML mapping")
    return data


def _deep_merge(base: dict[str, Any], updates: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, value in updates.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def _processes(runtime: dict[str, Any]) -> dict[str, dict[str, Any]]:
    configured = runtime.get("processes") or {}
    if not isinstance(configured, dict):
        configured = {}
    return _deep_merge(DEFAULT_PROCESSES, configured)


def _apply_profile(source_runtime: dict[str, Any], profile: str | None) -> dict[str, Any]:
    if not profile:
        return dict(source_runtime)
    profiles = source_runtime.get("profiles") or {}
    if not isinstance(profiles, dict):
        return dict(source_runtime)
    overlay = profiles.get(profile) or {}
    if not isinstance(overlay, dict):
        return dict(source_runtime)
    base = {key: value for key, value in source_runtime.items() if key != "profiles"}
    merged = _deep_merge(base, overlay)
    merged["profiles"] = profiles
    return merged


def _storage_config(runtime: dict[str, Any]) -> dict[str, int]:
    recorder = runtime.get("recorder") or {}
    if not isinstance(recorder, dict):
        recorder = {}
    return {
        "max_file_bytes": int(recorder.get("max_file_bytes", 1_073_741_824)),
        "max_total_bytes": int(recorder.get("max_total_bytes", 1_000_000_000_000)),
    }


def _radar_config(runtime: dict[str, Any]) -> dict[str, Any]:
    radar = runtime.get("radar") or {}
    if not isinstance(radar, dict):
        radar = {}
    radars = radar.get("radars") or []
    if not isinstance(radars, list):
        radars = []
    return {
        "radars": radars,
        "log_level": str(radar.get("log_level", "info")),
    }


def build_car_stream_config(runtime: dict[str, Any], endpoints: dict[str, dict[str, str]]) -> dict[str, Any]:
    heartbeat_ms = int((runtime.get("manager") or {}).get("heartbeat_ms", 1000))
    storage = _storage_config(runtime)
    radar = _radar_config(runtime)
    recorder = runtime.get("recorder") or {}
    if not isinstance(recorder, dict):
        recorder = {}

    return {
        "heartbeat_ms": heartbeat_ms,
        "radar": {
            "radars": radar["radars"],
            "det_out": [endpoints["radar_tracks"]["bind"], "radar_det"],
            "debug_out": [endpoints["radar_debug"]["bind"], "radar_debug"],
            "log_level": radar["log_level"],
        },
        "recorder": {
            "log_level": str(recorder.get("log_level", "info")),
            "radar_det": {
                "connect": endpoints["radar_tracks"]["connect"],
                "topic": "",
                **storage,
            },
            "radar_debug": {
                "connect": endpoints["radar_debug"]["connect"],
                "topic": "",
                **storage,
            },
            "imu": {
                "connect": endpoints["imu"]["connect"],
                "topic": "",
                **storage,
            },
            "vis_det": {
                "connect": endpoints["vis_detections"]["connect"],
                "topic": "",
                **storage,
            },
        },
    }


def _write_yaml(path: Path, data: dict[str, Any]) -> None:
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def generate_config(
    runtime_path: str | Path,
    run_root: str | Path = "runs",
    profile: str | None = None,
    no_ui: bool = False,
) -> GeneratedConfig:
    """Generate the Phase 2 run directory and child config files."""

    assert_valid_endpoint_map()
    source_runtime_path = Path(runtime_path).resolve()
    original_runtime = load_runtime(source_runtime_path)
    source_runtime = _apply_profile(original_runtime, profile)
    endpoints = endpoints_as_dict()

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = Path(run_root).resolve() / f"radarsmonitor_{stamp}"
    for subdir in ("process_configs", "logs", "recordings", "telemetry"):
        (run_dir / subdir).mkdir(parents=True, exist_ok=True)

    processes = _processes(source_runtime)
    if no_ui:
        processes = _deep_merge(processes, {"ui": {"enabled": False}})

    generated_runtime = dict(source_runtime)
    generated_runtime["project_name"] = source_runtime.get("project_name", "radarsmonitor")
    generated_runtime["profile"] = profile or source_runtime.get("profile", "sim")
    generated_runtime["source_runtime_path"] = str(source_runtime_path)
    generated_runtime["run_dir"] = str(run_dir)
    generated_runtime["manager"] = _deep_merge(
        {"heartbeat_ms": 1000, "restart": {"max_restarts": 0, "backoff_sec": 2.0}},
        source_runtime.get("manager") or {},
    )
    generated_runtime["radar_scope"] = _deep_merge(
        DEFAULT_RADAR_SCOPE,
        source_runtime.get("radar_scope") or {},
    )
    generated_runtime["processes"] = processes
    generated_runtime["endpoints"] = endpoints

    runtime_generated_path = run_dir / "runtime.generated.yaml"
    endpoints_path = run_dir / "endpoints.yaml"
    car_stream_path = run_dir / "car_stream.generated.json"
    manifest_path = run_dir / "manifest.json"

    _write_yaml(runtime_generated_path, generated_runtime)
    _write_yaml(endpoints_path, endpoints)
    _write_json(car_stream_path, build_car_stream_config(generated_runtime, endpoints))

    process_configs: dict[str, Path] = {}
    sim_config = {
        "name": "sim_telemetry",
        "endpoint": endpoints["telemetry_ingress"]["connect"],
        "log_path": str(run_dir / "logs" / "sim_telemetry.log"),
    }
    ui_config = {
        "name": "ui",
        "runtime": str(runtime_generated_path),
        "log_path": str(run_dir / "logs" / "ui.log"),
    }
    process_payloads = {
        "sim_telemetry": sim_config,
        "ui": ui_config,
        "radar": {"mode": processes.get("radar", {}).get("mode", "sim"), "endpoint": endpoints["telemetry_ingress"]["connect"], "car_stream_config": str(car_stream_path)},
        "radar_bridge": {
            "mode": "protobuf_to_json",
            "radar_tracks": endpoints["radar_tracks"]["connect"],
            "telemetry": endpoints["telemetry_ingress"]["connect"],
        },
        "motion": {"mode": "sim", "endpoint": endpoints["telemetry_ingress"]["connect"]},
        "inference": build_inference_process_config(generated_runtime, endpoints),
        "recorder": {"mode": "sim", "endpoint": endpoints["telemetry_ingress"]["connect"], "car_stream_config": str(car_stream_path)},
        "gpio": {"mode": "stub", "endpoint": endpoints["telemetry_ingress"]["connect"]},
    }
    for name, payload in process_payloads.items():
        path = run_dir / "process_configs" / f"{name}.json"
        _write_json(path, payload)
        process_configs[name] = path

    manifest = {
        "schema": "radarsmonitor.manager.manifest.v1",
        "created_ns": time.time_ns(),
        "runtime_source": str(source_runtime_path),
        "runtime_generated": str(runtime_generated_path),
        "car_stream_generated": str(car_stream_path),
        "endpoints": str(endpoints_path),
        "process_configs": {name: str(path) for name, path in process_configs.items()},
        "run_dir": str(run_dir),
        "profile": generated_runtime["profile"],
    }
    _write_json(manifest_path, manifest)

    return GeneratedConfig(
        runtime_path=runtime_generated_path,
        run_dir=run_dir,
        runtime=generated_runtime,
        endpoints=endpoints,
        process_configs=process_configs,
        car_stream_path=car_stream_path,
        manifest_path=manifest_path,
    )
