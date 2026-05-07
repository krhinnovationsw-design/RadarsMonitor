from __future__ import annotations

from video_holes.direct_tile import DirectRtspTile, VideoHole
from video_holes.runtime_loader import StreamConfig
from video_holes.stream_router import VideoStreamRouter


class VideoHolePool:
    """Owns visible native video holes and direct-sink pipelines.

    This is the V1 integration layer:
      - the real tactical UI owns geometry
      - this pool creates one native video hole per visible region
      - one DirectRtspTile pipeline is bound to each hole
    """

    def __init__(self, content_widget, streams: dict[int, StreamConfig], max_holes: int = 8, render_mode: str = "deepstream"):
        self.content = content_widget
        self.streams = streams
        self.router = VideoStreamRouter(streams)
        self.max_holes = max_holes
        self.render_mode = str(render_mode or "deepstream").lower()
        self.holes: list[VideoHole] = [VideoHole(content_widget, i) for i in range(max_holes)]
        self.tiles: list[DirectRtspTile] = []
        if self.render_mode != "deepstream":
            self.tiles = [DirectRtspTile(self.holes[i], f"tile{i}") for i in range(max_holes)]
        self.active_regions: dict[int, tuple[int, str]] = {}
        self._last_region_sig: tuple | None = None

    def apply_regions(self, regions: list[dict]):
        # Only visible regions become live video holes.
        visible = [r for r in regions if r.get("visible", True)]
        visible = visible[: self.max_holes]

        region_sig = tuple(
            (
                int(r.get("slot", i)),
                int(r["stream_id"]),
                int(r["x"]),
                int(r["y"]),
                int(r["w"]),
                int(r["h"]),
                str(r.get("mode_role", "")),
            )
            for i, r in enumerate(visible)
        )
        if region_sig != self._last_region_sig:
            print(f"VIDEO_HOLE_POOL apply regions={len(visible)}", flush=True)
            self._last_region_sig = region_sig
        next_active: dict[int, tuple[int, str]] = {}

        for i, r in enumerate(visible):
            sid = int(r["stream_id"])
            role = str(r.get("mode_role", ""))
            stream = self.router.select(sid)
            self.holes[i].set_region(int(r["x"]), int(r["y"]), int(r["w"]), int(r["h"]))
            next_active[i] = (sid, role)

            if self.render_mode == "deepstream":
                continue
            if stream is None:
                print(f"VIDEO_HOLE_POOL missing stream_id={sid}", flush=True)
                self.tiles[i].stop()
                continue

            # DirectRtspTile.ensure_stream() restarts only when stream id changes.
            # Geometry-only changes are handled by VideoHole.set_region() above.
            self.tiles[i].ensure_stream(stream)

        # Hide/stop unused holes.
        for i in range(len(visible), self.max_holes):
            if i in self.active_regions:
                if self.render_mode != "deepstream":
                    self.tiles[i].stop()
            self.holes[i].hide_hole()

        self.active_regions = next_active

    def update_stream_health(self, payload: dict) -> None:
        self.router.update_health(payload)
        if self.render_mode == "deepstream":
            return
        # Re-select URIs for visible slots without disturbing geometry.
        for slot, (sid, _role) in self.active_regions.items():
            stream = self.router.select(sid)
            if stream is None:
                self.tiles[slot].stop()
            else:
                self.tiles[slot].ensure_stream(stream)

    def raise_holes(self):
        for hole in self.holes:
            if hole.isVisible():
                hole.raise_()

    def hide_holes(self):
        for hole in self.holes:
            hole.hide_hole()

    def active_display_targets(self) -> list[dict]:
        targets: list[dict] = []
        for slot in sorted(self.active_regions):
            sid, role = self.active_regions[slot]
            hole = self.holes[slot]
            if not hole.isVisible():
                continue
            targets.append(
                {
                    "slot": int(slot),
                    "stream_id": int(sid),
                    "window_id": int(hole.winId()),
                    "role": role,
                }
            )
        return targets

    def stop_all(self):
        for tile in self.tiles:
            tile.stop()
