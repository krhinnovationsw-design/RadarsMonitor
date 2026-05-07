"""Generated endpoint map defaults for Phase 1.

The current tactical UI already uses port 5557 for telemetry and 5558 for UI
commands. Internal manager control channels therefore start at 5601 to avoid
colliding with the UI transition path and with the team sample runner's 5561
collision risk.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Iterable


_TCP_PORT_RE = re.compile(r"^tcp://(?:\*|localhost|127\.0\.0\.1|0\.0\.0\.0):(?P<port>\d+)$")


@dataclass(frozen=True)
class Endpoint:
    name: str
    bind: str
    connect: str
    owner: str
    purpose: str


DEFAULT_ENDPOINTS: tuple[Endpoint, ...] = (
    Endpoint("ui_telemetry_pub", "tcp://*:5557", "tcp://127.0.0.1:5557", "manager_or_bridge", "JSON telemetry consumed by tactical UI"),
    Endpoint("ui_commands_pub", "tcp://*:5558", "tcp://127.0.0.1:5558", "manager", "JSON commands from tactical UI during transition"),
    Endpoint("telemetry_ingress", "tcp://*:5657", "tcp://127.0.0.1:5657", "manager", "JSON telemetry ingress from simulated/real child processes"),
    Endpoint("manager_to_radar", "tcp://*:5601", "tcp://127.0.0.1:5601", "manager", "protobuf radar config/control PUB"),
    Endpoint("radar_to_manager", "tcp://*:5602", "tcp://127.0.0.1:5602", "radar", "protobuf radar responses PUB"),
    Endpoint("manager_to_recorder", "tcp://*:5603", "tcp://127.0.0.1:5603", "manager", "protobuf recorder config/control PUB"),
    Endpoint("recorder_to_manager", "tcp://*:5604", "tcp://127.0.0.1:5604", "recorder", "protobuf recorder responses PUB"),
    Endpoint("manager_to_motion", "tcp://*:5605", "tcp://127.0.0.1:5605", "manager", "motion config/control PUB"),
    Endpoint("motion_to_manager", "tcp://*:5606", "tcp://127.0.0.1:5606", "motion", "motion responses PUB"),
    Endpoint("manager_to_inference", "tcp://*:5607", "tcp://127.0.0.1:5607", "manager", "inference config/control PUB"),
    Endpoint("inference_to_manager", "tcp://*:5608", "tcp://127.0.0.1:5608", "inference", "inference responses PUB"),
    Endpoint("manager_to_gpio", "tcp://*:5609", "tcp://127.0.0.1:5609", "manager", "GPIO config/control PUB"),
    Endpoint("gpio_to_manager", "tcp://*:5610", "tcp://127.0.0.1:5610", "gpio", "GPIO responses PUB"),
    Endpoint("radar_tracks", "tcp://*:5571", "tcp://127.0.0.1:5571", "radar", "protobuf radar track stream for recorder/bridge"),
    Endpoint("radar_debug", "tcp://*:5572", "tcp://127.0.0.1:5572", "radar", "protobuf radar debug stream for recorder"),
    Endpoint("vis_detections", "tcp://*:5573", "tcp://127.0.0.1:5573", "inference", "visual detection metadata stream for recorder/bridge"),
    Endpoint("imu", "tcp://*:5574", "tcp://127.0.0.1:5574", "motion", "IMU metadata stream for recorder"),
    Endpoint("recorder_status", "tcp://*:5575", "tcp://127.0.0.1:5575", "recorder", "recorder status telemetry"),
)


def _tcp_port(endpoint: str) -> int | None:
    match = _TCP_PORT_RE.match(endpoint)
    if not match:
        return None
    port = int(match.group("port"))
    if not 0 < port <= 65535:
        return None
    return port


def endpoints_as_dict(endpoints: Iterable[Endpoint] = DEFAULT_ENDPOINTS) -> dict[str, dict[str, str]]:
    """Return endpoints as a serializable mapping keyed by endpoint name."""

    return {ep.name: asdict(ep) for ep in endpoints}


def validate_endpoint_map(endpoints: Iterable[Endpoint] = DEFAULT_ENDPOINTS) -> list[str]:
    """Return validation errors for duplicate names/binds/ports."""

    errors: list[str] = []
    names: dict[str, Endpoint] = {}
    binds: dict[str, Endpoint] = {}
    ports: dict[int, Endpoint] = {}

    for ep in endpoints:
        if ep.name in names:
            errors.append(f"duplicate endpoint name: {ep.name}")
        names[ep.name] = ep

        if ep.bind in binds:
            errors.append(f"duplicate bind endpoint: {ep.bind} ({binds[ep.bind].name}, {ep.name})")
        binds[ep.bind] = ep

        port = _tcp_port(ep.bind)
        if port is None:
            errors.append(f"invalid tcp bind endpoint for {ep.name}: {ep.bind}")
            continue
        if port in ports:
            errors.append(f"duplicate bind port {port}: {ports[port].name}, {ep.name}")
        ports[port] = ep

    return errors


def assert_valid_endpoint_map(endpoints: Iterable[Endpoint] = DEFAULT_ENDPOINTS) -> None:
    """Raise `ValueError` if the endpoint map is not safe to generate."""

    errors = validate_endpoint_map(endpoints)
    if errors:
        raise ValueError("; ".join(errors))


if __name__ == "__main__":
    assert_valid_endpoint_map()
    for name, data in endpoints_as_dict().items():
        print(f"{name}: {data['bind']} -> {data['connect']} ({data['owner']})")
