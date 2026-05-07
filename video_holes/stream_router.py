from __future__ import annotations

import time
from dataclasses import dataclass, replace

from video_holes.runtime_loader import StreamConfig


@dataclass
class StreamHealth:
    raw_ok: bool = True
    infer_ok: bool = False
    last_update: float = 0.0
    reason: str = "initial"


class VideoStreamRouter:
    """Selects the best display URI for a tile.

    V1 displays raw RTSP by default. If an inference/annotated stream is
    configured and recently reported healthy, the router selects it. If the
    inference stream is missing or unhealthy, the same slot falls back to raw.
    """

    def __init__(self, streams: dict[int, StreamConfig], health_ttl_sec: float = 4.0):
        self.streams = streams
        self.health_ttl_sec = float(health_ttl_sec)
        self.health: dict[int, StreamHealth] = {}

    def update_health(self, payload: dict) -> None:
        streams = payload.get("streams", [])
        if not isinstance(streams, list):
            return
        now = time.monotonic()
        for item in streams:
            try:
                sid = int(item.get("stream_id", item.get("id")))
            except Exception:
                continue
            self.health[sid] = StreamHealth(
                raw_ok=bool(item.get("raw_ok", True)),
                infer_ok=bool(item.get("infer_ok", item.get("annotated_ok", False))),
                last_update=now,
                reason=str(item.get("reason", "health")),
            )
            infer_uri = item.get("infer_uri") or item.get("annotated_uri")
            if infer_uri and sid in self.streams:
                self.streams[sid] = replace(self.streams[sid], infer_uri=str(infer_uri))

    def select(self, stream_id: int) -> StreamConfig | None:
        base = self.streams.get(int(stream_id))
        if base is None:
            return None
        h = self.health.get(int(stream_id), StreamHealth())
        fresh = h.last_update > 0 and (time.monotonic() - h.last_update) <= self.health_ttl_sec
        if base.infer_uri and fresh and h.infer_ok:
            return replace(base, raw_uri=base.infer_uri)
        if h.raw_ok:
            return base
        return None
