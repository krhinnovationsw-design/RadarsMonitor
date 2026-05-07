from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class RadarScopeConfig:
    max_range_m: float = 50.0
    inner_coverage_radius_m: float = 27.0
    no_detect_axes_deg: tuple[float, ...] = (0.0, 90.0, 180.0, 270.0)
    no_detect_width_deg: float = 12.0
    inner_blind_width_deg: float = 15.0
    outer_panel_width_deg: float = 54.0
    sector_label_radius_m: float = 53.5
    radar_fov_deg: float = 75.0
    day_fov_deg: float = 65.0
    ir_fov_deg: float = 48.0
    sector_centers_deg: tuple[float, ...] = (120.0, 160.0, 20.0, 60.0, 200.0, 240.0, 300.0, 340.0)
    sector_labels: tuple[str, ...] = ("FL-A", "FL-B", "FR-A", "FR-B", "RL-A", "RL-B", "RR-A", "RR-B")
    colors_by_corner: tuple[str, ...] = ("#00BCD4", "#00D97A", "#EDA800", "#6E28E0")
    panel_color: str = "#1C6DFF"
    inner_color: str = "#7A4CFF"
    blind_color: str = "#821D2D"
    schema: str = "radarsmonitor.installation.radar_scope.v1"
    source: str = "defaults"


DEFAULT_RADAR_SCOPE = RadarScopeConfig()


def radar_scope_defaults_dict() -> dict[str, Any]:
    return {
        "schema": DEFAULT_RADAR_SCOPE.schema,
        "max_range_m": DEFAULT_RADAR_SCOPE.max_range_m,
        "inner_coverage_radius_m": DEFAULT_RADAR_SCOPE.inner_coverage_radius_m,
        "no_detect_axes_deg": list(DEFAULT_RADAR_SCOPE.no_detect_axes_deg),
        "no_detect_width_deg": DEFAULT_RADAR_SCOPE.no_detect_width_deg,
        "inner_blind_width_deg": DEFAULT_RADAR_SCOPE.inner_blind_width_deg,
        "outer_panel_width_deg": DEFAULT_RADAR_SCOPE.outer_panel_width_deg,
        "sector_label_radius_m": DEFAULT_RADAR_SCOPE.sector_label_radius_m,
        "radar_fov_deg": DEFAULT_RADAR_SCOPE.radar_fov_deg,
        "day_fov_deg": DEFAULT_RADAR_SCOPE.day_fov_deg,
        "ir_fov_deg": DEFAULT_RADAR_SCOPE.ir_fov_deg,
        "sector_centers_deg": list(DEFAULT_RADAR_SCOPE.sector_centers_deg),
        "sector_labels": list(DEFAULT_RADAR_SCOPE.sector_labels),
        "colors_by_corner": list(DEFAULT_RADAR_SCOPE.colors_by_corner),
        "panel_color": DEFAULT_RADAR_SCOPE.panel_color,
        "inner_color": DEFAULT_RADAR_SCOPE.inner_color,
        "blind_color": DEFAULT_RADAR_SCOPE.blind_color,
    }


def _as_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _float_tuple(value: Any, default: tuple[float, ...], *, count: int | None = None) -> tuple[float, ...]:
    if not isinstance(value, (list, tuple)):
        return default
    try:
        out = tuple(float(x) for x in value)
    except (TypeError, ValueError):
        return default
    if count is not None and len(out) != count:
        return default
    return out


def _str_tuple(value: Any, default: tuple[str, ...], *, count: int | None = None) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return default
    out = tuple(str(x) for x in value)
    if count is not None and len(out) != count:
        return default
    return out


def _merge_scope_sections(runtime: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for section in (
        runtime.get("radar_scope"),
        (runtime.get("radar") or {}).get("scope") if isinstance(runtime.get("radar"), dict) else None,
        (runtime.get("installation") or {}).get("radar_scope") if isinstance(runtime.get("installation"), dict) else None,
        (runtime.get("ui") or {}).get("radar_scope") if isinstance(runtime.get("ui"), dict) else None,
    ):
        if isinstance(section, dict):
            merged.update(section)
    return merged


def _centers_from_radar_list(runtime: dict[str, Any], default: tuple[float, ...]) -> tuple[float, ...]:
    radar = runtime.get("radar") or {}
    if not isinstance(radar, dict):
        return default
    radars = radar.get("radars") or []
    if not isinstance(radars, list):
        return default
    centers = list(default)
    changed = False
    for item in radars:
        if not isinstance(item, dict):
            continue
        try:
            inst = int(item.get("installment", item.get("id")))
        except (TypeError, ValueError):
            continue
        if not 0 <= inst < len(centers):
            continue
        for key in ("scope_center_deg", "azimuth_deg", "boresight_deg", "center_deg"):
            if key in item:
                centers[inst] = _as_float(item.get(key), centers[inst])
                changed = True
                break
    return tuple(centers) if changed else default


def radar_scope_from_runtime(runtime: dict[str, Any], *, source: str = "runtime") -> RadarScopeConfig:
    section = _merge_scope_sections(runtime)
    base = DEFAULT_RADAR_SCOPE
    centers = _float_tuple(section.get("sector_centers_deg"), base.sector_centers_deg, count=8)
    centers = _centers_from_radar_list(runtime, centers)
    labels = _str_tuple(section.get("sector_labels"), base.sector_labels, count=8)
    colors = _str_tuple(section.get("colors_by_corner"), base.colors_by_corner, count=4)
    return replace(
        base,
        max_range_m=_as_float(section.get("max_range_m"), base.max_range_m),
        inner_coverage_radius_m=_as_float(section.get("inner_coverage_radius_m"), base.inner_coverage_radius_m),
        no_detect_axes_deg=_float_tuple(section.get("no_detect_axes_deg"), base.no_detect_axes_deg),
        no_detect_width_deg=_as_float(section.get("no_detect_width_deg"), base.no_detect_width_deg),
        inner_blind_width_deg=_as_float(section.get("inner_blind_width_deg"), base.inner_blind_width_deg),
        outer_panel_width_deg=_as_float(section.get("outer_panel_width_deg"), base.outer_panel_width_deg),
        sector_label_radius_m=_as_float(section.get("sector_label_radius_m"), base.sector_label_radius_m),
        radar_fov_deg=_as_float(section.get("radar_fov_deg"), base.radar_fov_deg),
        day_fov_deg=_as_float(section.get("day_fov_deg"), base.day_fov_deg),
        ir_fov_deg=_as_float(section.get("ir_fov_deg"), base.ir_fov_deg),
        sector_centers_deg=centers,
        sector_labels=labels,
        colors_by_corner=colors,
        panel_color=str(section.get("panel_color", base.panel_color)),
        inner_color=str(section.get("inner_color", base.inner_color)),
        blind_color=str(section.get("blind_color", base.blind_color)),
        source=source,
    )


def load_radar_scope_config(runtime_path: str | Path | None) -> RadarScopeConfig:
    if not runtime_path:
        return DEFAULT_RADAR_SCOPE
    path = Path(runtime_path)
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except Exception:
        return DEFAULT_RADAR_SCOPE
    if not isinstance(data, dict):
        return DEFAULT_RADAR_SCOPE
    return radar_scope_from_runtime(data, source=str(path))
