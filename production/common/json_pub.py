from __future__ import annotations

import json
import time
from typing import Any

import zmq


class JsonPublisher:
    """Small helper for JSON-over-ZMQ telemetry processes."""

    def __init__(self, endpoint: str, *, connect: bool = False) -> None:
        self.endpoint = endpoint
        self.ctx = zmq.Context.instance()
        self.pub = self.ctx.socket(zmq.PUB)
        if connect:
            self.pub.connect(endpoint)
        else:
            self.pub.bind(endpoint)

    def publish(self, topic: str, payload: dict[str, Any]) -> None:
        payload.setdefault("ts_ns", time.time_ns())
        self.pub.send_multipart(
            [topic.encode("utf-8"), json.dumps(payload, separators=(",", ":")).encode("utf-8")]
        )

    def status(self, name: str, *, state: str = "ok", **extra: Any) -> None:
        payload = {"name": name, "state": state, "heartbeat_ns": time.time_ns()}
        payload.update(extra)
        self.publish("process/status", payload)

    def close(self) -> None:
        self.pub.close(linger=0)
