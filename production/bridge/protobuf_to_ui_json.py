#!/usr/bin/env python3
from __future__ import annotations

import argparse
import logging
import math
import os
import signal
import time
from typing import Any

import zmq

from production.common.json_pub import JsonPublisher
from production.common.zmq_proto import parse_envelope
from production.proto import communication_pb2 as pb


LOG = logging.getLogger("radars.bridge.radar")


def _target_class(value: int) -> str:
    if value <= 0:
        return "object"
    try:
        char = chr(value).lower()
    except (OverflowError, ValueError):
        return "object"
    return {
        "h": "person",
        "n": "noise",
        "c": "car",
        "t": "truck",
    }.get(char, char)


def _track_to_json(track: pb.RadarTrack) -> dict[str, Any]:
    rng = float(track.range)
    if rng <= 0.0:
        rng = math.sqrt(float(track.x) ** 2 + float(track.y) ** 2 + float(track.z) ** 2)
    return {
        "id": int(track.id),
        "x": round(float(track.x), 3),
        "y": round(float(track.y), 3),
        "z": round(float(track.z), 3),
        "vx": round(float(track.vx), 3),
        "vy": round(float(track.vy), 3),
        "vz": round(float(track.vz), 3),
        "range": round(rng, 3),
        "doppler": round(float(track.doppler), 3),
        "age": float(track.age),
        "assoc_dets": int(track.assoc_dets),
        "class": _target_class(int(track.target_class)),
        "target_class": int(track.target_class),
        "conf": 0.85,
    }


def _recorded_frame_from_payload(payload: bytes) -> pb.RecordedFrame | None:
    frame = pb.RecordedFrame()
    try:
        frame.ParseFromString(payload)
    except Exception:
        return None
    if frame.WhichOneof("payload") == "radar_det":
        return frame
    return None


def _radar_detection_from_payload(payload: bytes) -> pb.RecorderRadarDetection | None:
    det = pb.RecorderRadarDetection()
    try:
        det.ParseFromString(payload)
    except Exception:
        return None
    if det.radar_id or det.frame_number or det.tracks:
        return det
    return None


def _detections_from_frames(frames: list[bytes]) -> list[pb.RecorderRadarDetection]:
    payloads = frames[1:] if len(frames) > 1 and frames[0].startswith(b"radar_det") else frames
    if len(payloads) >= 2 and len(payloads[0]) == 4:
        try:
            envelope = parse_envelope(payloads[0], payloads[1], pb.Message)
        except Exception:
            envelope = None
        if envelope and envelope.payload_case == "recorder_data_record":
            recorded = envelope.message.recorder_data_record
            if recorded.WhichOneof("payload") == "radar_det":
                return [recorded.radar_det]

    detections: list[pb.RecorderRadarDetection] = []
    for payload in payloads:
        recorded = _recorded_frame_from_payload(payload)
        if recorded is not None:
            detections.append(recorded.radar_det)
            continue
        det = _radar_detection_from_payload(payload)
        if det is not None:
            detections.append(det)
    return detections


class RadarTrackBridge:
    def __init__(
        self,
        *,
        radar_tracks_endpoint: str,
        telemetry_endpoint: str,
        radar_topic: str = "radar_det",
        connect_radar: bool = True,
        telemetry_connect: bool = True,
    ) -> None:
        self.running = True
        self.ctx = zmq.Context.instance()
        self.sub = self.ctx.socket(zmq.SUB)
        if connect_radar:
            self.sub.connect(radar_tracks_endpoint)
        else:
            self.sub.bind(radar_tracks_endpoint)
        self.sub.setsockopt(zmq.SUBSCRIBE, radar_topic.encode("utf-8"))
        self.sub.setsockopt(zmq.RCVTIMEO, 100)
        self.pub = JsonPublisher(telemetry_endpoint, connect=telemetry_connect)
        self.decode_errors = 0
        self.messages = 0
        self.last_publish_ns = 0
        self._closed = False

    def loop(self) -> None:
        LOG.info("bridging protobuf radar tracks to UI JSON")
        next_status = 0.0
        try:
            while self.running:
                now = time.monotonic()
                try:
                    frames = self.sub.recv_multipart()
                except zmq.Again:
                    frames = []
                if frames:
                    self._handle_frames(frames)
                if now >= next_status:
                    next_status = now + 1.0
                    self.pub.status(
                        "radar_bridge",
                        mode="protobuf_to_json",
                        messages=self.messages,
                        decode_errors=self.decode_errors,
                        last_publish_ns=self.last_publish_ns,
                    )
        finally:
            self.close()

    def stop(self) -> None:
        self.running = False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.sub.close(linger=0)
        self.pub.close()

    def _handle_frames(self, frames: list[bytes]) -> None:
        detections = _detections_from_frames(frames)
        if not detections:
            self.decode_errors += 1
            LOG.debug("could not decode radar detection from %d frame(s)", len(frames))
            return
        for det in detections:
            installment = int(det.radar_id)
            payload = {
                "schema": "radarsmonitor.ui.radar_tracks.v1",
                "frame_number": int(det.frame_number),
                "corner": installment // 2,
                "installment": installment,
                "channel": installment,
                "tracks": [_track_to_json(track) for track in det.tracks],
            }
            self.pub.publish(f"radar/{installment}/tracks", payload)
            self.messages += 1
            self.last_publish_ns = int(payload["ts_ns"])


def main() -> int:
    parser = argparse.ArgumentParser(description="Bridge protobuf radar detections to tactical UI JSON")
    parser.add_argument("--radar-tracks", default=os.environ.get("RADARSMONITOR_RADAR_TRACKS", "tcp://127.0.0.1:5571"))
    parser.add_argument("--telemetry", default=os.environ.get("RADARSMONITOR_TELEMETRY_INGRESS", "tcp://127.0.0.1:5657"))
    parser.add_argument("--radar-topic", default="radar_det")
    parser.add_argument("--bind-radar", action="store_true", help="bind instead of connect to the radar track stream")
    parser.add_argument("--bind-telemetry", action="store_true", help="bind instead of connect to telemetry")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-8s %(name)s %(message)s",
    )
    bridge = RadarTrackBridge(
        radar_tracks_endpoint=args.radar_tracks,
        telemetry_endpoint=args.telemetry,
        radar_topic=args.radar_topic,
        connect_radar=not args.bind_radar,
        telemetry_connect=not args.bind_telemetry,
    )
    signal.signal(signal.SIGTERM, lambda *_: bridge.stop())
    signal.signal(signal.SIGINT, lambda *_: bridge.stop())
    bridge.loop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
