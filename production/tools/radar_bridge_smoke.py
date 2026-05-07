#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import logging
import threading
import time
from typing import Any

import zmq

from production.bridge.protobuf_to_ui_json import RadarTrackBridge
from production.proto import communication_pb2 as pb


def _make_frame() -> bytes:
    frame = pb.RecordedFrame(wall_ns=time.time_ns())
    det = frame.radar_det
    det.frame_number = 42
    det.radar_id = 3
    det.tracks.append(
        pb.RadarTrack(
            id=7,
            radar_id=3,
            x=1.5,
            y=12.25,
            z=0.0,
            vx=0.1,
            vy=-0.2,
            range=12.34,
            doppler=-0.2,
            age=0.05,
            assoc_dets=2,
            target_class=ord("h"),
        )
    )
    return frame.SerializeToString()


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Phase 7 radar protobuf-to-UI bridge smoke test")
    parser.add_argument("--base-port", type=int, default=6657)
    parser.add_argument("--duration-sec", type=float, default=4.0)
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-8s %(name)s %(message)s",
    )

    tracks_bind = f"tcp://*:{args.base_port}"
    tracks_connect = f"tcp://127.0.0.1:{args.base_port}"
    telemetry_bind = f"tcp://*:{args.base_port + 1}"
    telemetry_connect = f"tcp://127.0.0.1:{args.base_port + 1}"

    ctx = zmq.Context.instance()
    radar_pub = ctx.socket(zmq.PUB)
    radar_pub.bind(tracks_bind)
    collector = ctx.socket(zmq.SUB)
    collector.bind(telemetry_bind)
    collector.setsockopt(zmq.SUBSCRIBE, b"")
    collector.setsockopt(zmq.RCVTIMEO, 100)

    bridge = RadarTrackBridge(radar_tracks_endpoint=tracks_connect, telemetry_endpoint=telemetry_connect)
    thread = threading.Thread(target=bridge.loop, daemon=True)
    thread.start()
    time.sleep(0.5)

    payload = _make_frame()
    deadline = time.monotonic() + args.duration_sec
    collected: dict[str, Any] = {"topics": set()}
    next_send = 0.0
    while time.monotonic() < deadline:
        now = time.monotonic()
        if now >= next_send:
            radar_pub.send_multipart([b"radar_det", payload])
            next_send = now + 0.2
        try:
            topic_b, body_b = collector.recv_multipart()
        except zmq.Again:
            continue
        topic = topic_b.decode("utf-8", errors="replace")
        collected["topics"].add(topic)
        try:
            body = json.loads(body_b.decode("utf-8"))
        except json.JSONDecodeError:
            continue
        if topic == "radar/3/tracks":
            collected["radar"] = body
        elif topic == "process/status":
            collected["status"] = body
        if "radar" in collected and "status" in collected:
            break

    bridge.stop()
    thread.join(timeout=1.0)
    radar_pub.close(linger=0)
    collector.close(linger=0)

    radar = collected.get("radar") or {}
    tracks = radar.get("tracks") or []
    checks = {
        "radar_topic": "radar/3/tracks" in collected["topics"],
        "installment": radar.get("installment") == 3,
        "track_decoded": bool(tracks) and tracks[0].get("id") == 7 and tracks[0].get("class") == "person",
        "status_topic": bool(collected.get("status")),
    }
    print(f"topics={sorted(collected['topics'])}")
    print(f"radar={radar}")
    print(f"status={collected.get('status')}")
    print(f"checks={checks}")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
