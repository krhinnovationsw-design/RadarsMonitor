#!/usr/bin/env python3
from __future__ import annotations

import argparse
import logging
import time

import zmq

from production.common.zmq_proto import DecodedEnvelope, ZmqProtoComm
from production.manager.control_messages import wrap
from production.proto import communication_pb2 as pb


LOG = logging.getLogger("radars.fake_real_radar")


class FakeRealRadar:
    def __init__(self, *, pub_bind: str, sub_connect: str, tracks_bind: str, exit_after_sec: float) -> None:
        self.running = True
        self.initialized = False
        self.exit_after_sec = exit_after_sec
        self.control = ZmqProtoComm(pub_bind=pub_bind, sub_connect=sub_connect)
        self.control.subscribe_many(("radar_init_req", "heartbeat_ping", "radar_toggle_id", "turn_off_req"))
        self.ctx = zmq.Context.instance()
        self.tracks = self.ctx.socket(zmq.PUB)
        self.tracks.bind(tracks_bind)

    def run(self) -> int:
        start = time.monotonic()
        next_init = 0.0
        next_track = 0.0
        frame_number = 0
        while self.running:
            now = time.monotonic()
            if not self.initialized and now >= next_init:
                self.control.send(wrap("radar_init_client_req"))
                next_init = now + 0.25
            self.control.drain(self._handle_control)
            if self.initialized and now >= next_track:
                frame_number += 1
                self._publish_track(frame_number)
                next_track = now + 0.1
            if self.exit_after_sec > 0 and (now - start) >= self.exit_after_sec:
                LOG.info("fake radar exiting after %.2fs", self.exit_after_sec)
                return 0
            time.sleep(0.02)
        return 0

    def stop(self) -> None:
        self.running = False
        self.control.close()
        self.tracks.close(linger=0)

    def _handle_control(self, envelope: DecodedEnvelope) -> None:
        if envelope.payload_case == "radar_init_req":
            self.initialized = True
            self.control.send(wrap("radar_init_res", pb.RadarInitResponse(success=True)))
        elif envelope.payload_case == "heartbeat_ping":
            self.control.send(wrap("heartbeat_pong"))
        elif envelope.payload_case == "turn_off_req":
            self.running = False

    def _publish_track(self, frame_number: int) -> None:
        frame = pb.RecordedFrame(wall_ns=time.time_ns())
        det = frame.radar_det
        det.frame_number = frame_number
        det.radar_id = 2
        det.tracks.append(
            pb.RadarTrack(
                id=100 + frame_number,
                radar_id=2,
                x=2.0,
                y=18.0,
                range=18.11,
                doppler=-0.15,
                age=0.03,
                assoc_dets=3,
                target_class=ord("h"),
            )
        )
        self.tracks.send_multipart([b"radar_det", frame.SerializeToString()])


def main() -> int:
    parser = argparse.ArgumentParser(description="Fake C++-style radar child for Phase 7 smoke tests")
    parser.add_argument("--pub-bind", required=True)
    parser.add_argument("--sub-connect", required=True)
    parser.add_argument("--tracks-bind", required=True)
    parser.add_argument("--debug-bind", default="")
    parser.add_argument("--config", default="")
    parser.add_argument("--exit-after-sec", type=float, default=2.0)
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-8s %(name)s %(message)s",
    )
    radar = FakeRealRadar(
        pub_bind=args.pub_bind,
        sub_connect=args.sub_connect,
        tracks_bind=args.tracks_bind,
        exit_after_sec=args.exit_after_sec,
    )
    try:
        return radar.run()
    finally:
        radar.stop()


if __name__ == "__main__":
    raise SystemExit(main())
