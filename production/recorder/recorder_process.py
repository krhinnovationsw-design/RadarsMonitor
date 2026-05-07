#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import zmq

from production.common.json_pub import JsonPublisher
from production.common.zmq_proto import DecodedEnvelope, ZmqProtoComm
from production.manager.control_messages import wrap
from production.proto import communication_pb2 as pb


LOG = logging.getLogger("radars.recorder")
STREAMS = ("vis_det", "radar_det", "radar_debug", "imu")


@dataclass
class StreamState:
    name: str
    connect: str = ""
    topic: str = ""
    max_file_bytes: int = 0
    max_total_bytes: int = 0
    output_dir: Path | None = None
    socket: Any | None = None
    metadata_file: Any | None = None
    records_written: int = 0
    last_write_ns: int = 0

    @property
    def recording(self) -> bool:
        return self.output_dir is not None

    def as_status(self) -> dict[str, Any]:
        return {
            "recording": self.recording,
            "connect": self.connect,
            "topic": self.topic,
            "output_dir": str(self.output_dir) if self.output_dir else None,
            "records_written": self.records_written,
            "last_write_ns": self.last_write_ns,
        }


class SimRecorderProcess:
    def __init__(
        self,
        endpoint: str,
        *,
        connect: bool = False,
        pub_bind: str,
        sub_connect: str,
    ) -> None:
        self.running = True
        self.pub = JsonPublisher(endpoint, connect=connect)
        self.ctx = zmq.Context.instance()
        self.control = ZmqProtoComm(pub_bind=pub_bind, sub_connect=sub_connect, context=self.ctx)
        self.control.subscribe_many(("recorder_init_req", "recorder_record_mask", "heartbeat_ping", "turn_off_req"))
        self.streams: dict[str, StreamState] = {name: StreamState(name=name) for name in STREAMS}
        self.initialized = False
        self.init_error = ""
        self.last_mask_ack: dict[str, Any] | None = None
        self._next_init_request = 0.0
        self._next_status = 0.0
        self._next_metadata_tick = 0.0

    def loop(self) -> None:
        LOG.info("sim recorder publishing to %s", self.pub.endpoint)
        time.sleep(0.4)
        while self.running:
            now = time.monotonic()
            self._request_init_if_needed(now)
            self.control.drain(self._handle_control)
            self._drain_stream_sockets()
            self._write_active_ticks(now)
            if now >= self._next_status:
                self._next_status = now + 1.0
                self._publish_status()
            time.sleep(0.02)

    def stop(self) -> None:
        self.running = False
        for stream in self.streams.values():
            self._disable_stream(stream, reason="shutdown")
        self.control.close()
        self.pub.close()

    def _request_init_if_needed(self, now: float) -> None:
        if self.initialized or now < self._next_init_request:
            return
        self.control.send(wrap("recorder_init_client_req"))
        self._next_init_request = now + 0.5

    def _handle_control(self, envelope: DecodedEnvelope) -> None:
        case = envelope.payload_case
        if case == "recorder_init_req":
            self._apply_init(envelope.message.recorder_init_req)
        elif case == "recorder_record_mask":
            self._apply_record_mask(envelope.message.recorder_record_mask)
        elif case == "heartbeat_ping":
            self.control.send(wrap("heartbeat_pong"))
        elif case == "turn_off_req":
            self.running = False

    def _apply_init(self, request: pb.RecorderInitRequest) -> None:
        error = self._validate_init(request)
        if error:
            self.initialized = False
            self.init_error = error
            self.control.send(wrap("recorder_init_res", pb.RecorderInitResponse(success=False, error_msg=error)))
            return

        for stream in self.streams.values():
            self._disable_stream(stream, reason="reinit")

        def configure(name: str) -> None:
            stream = self.streams[name]
            endpoint = getattr(request, name)
            storage = getattr(request, f"{name}_storage")
            stream.connect = endpoint.connect
            stream.topic = endpoint.topic
            stream.max_file_bytes = int(storage.max_file_bytes)
            stream.max_total_bytes = int(storage.max_total_bytes)
            stream.records_written = 0
            stream.last_write_ns = 0

        for name in STREAMS:
            if request.HasField(name):
                configure(name)

        self.initialized = True
        self.init_error = ""
        self.control.send(wrap("recorder_init_res", pb.RecorderInitResponse(success=True)))
        self._publish_status()

    def _validate_init(self, request: pb.RecorderInitRequest) -> str:
        for name in STREAMS:
            if not request.HasField(name):
                continue
            endpoint = getattr(request, name)
            storage_name = f"{name}_storage"
            if not endpoint.connect:
                return f"{name}.connect: empty"
            if not endpoint.connect.startswith(("tcp://", "ipc://", "inproc://", "pgm://")):
                return f"{name}.connect: unsupported transport"
            if not request.HasField(storage_name):
                return f"{storage_name}: missing"
            storage = getattr(request, storage_name)
            if int(storage.max_file_bytes) <= 0:
                return f"{storage_name}.max_file_bytes: must be > 0"
            if int(storage.max_total_bytes) < int(storage.max_file_bytes):
                return f"{storage_name}.max_total_bytes: must be >= max_file_bytes"
        return ""

    def _apply_record_mask(self, mask: pb.RecorderRecordMask) -> None:
        if not self.initialized:
            error = "Recorder not initialized"
            self.last_mask_ack = {"success": False, "error_msg": error}
            self.control.send(wrap("recorder_record_mask_res", pb.RecorderRecordMaskResponse(success=False, error_msg=error)))
            return

        changed: dict[str, str] = {}
        for name in STREAMS:
            if not mask.HasField(name):
                changed[name] = "no_change"
                continue
            update = getattr(mask, name)
            kind = update.WhichOneof("kind")
            stream = self.streams[name]
            if kind == "set":
                self._enable_stream(stream, Path(update.set.absolute_dir))
                changed[name] = "set"
            elif kind == "unset":
                self._disable_stream(stream, reason="mask_unset")
                changed[name] = "unset"
            else:
                changed[name] = "no_change"

        self.last_mask_ack = {"success": True, "streams": changed}
        self.control.send(wrap("recorder_record_mask_res", pb.RecorderRecordMaskResponse(success=True)))
        self._publish_status()

    def _enable_stream(self, stream: StreamState, output_dir: Path) -> None:
        if not stream.connect:
            LOG.info("record mask references unconfigured stream %s", stream.name)
            return
        absolute_dir = output_dir.expanduser().resolve()
        if stream.output_dir == absolute_dir and stream.socket is not None:
            self._write_metadata(stream, "mask_set", {"output_dir": str(absolute_dir), "unchanged": True})
            return
        self._disable_stream(stream, reason="mask_replace")
        absolute_dir.mkdir(parents=True, exist_ok=True)
        stream.output_dir = absolute_dir
        stream.metadata_file = (absolute_dir / "metadata.jsonl").open("a", encoding="utf-8")
        sock = self.ctx.socket(zmq.SUB)
        sock.setsockopt(zmq.RCVTIMEO, 0)
        sock.connect(stream.connect)
        sock.setsockopt(zmq.SUBSCRIBE, stream.topic.encode("utf-8"))
        stream.socket = sock
        self._write_metadata(
            stream,
            "mask_set",
            {
                "connect": stream.connect,
                "topic": stream.topic,
                "output_dir": str(absolute_dir),
                "max_file_bytes": stream.max_file_bytes,
                "max_total_bytes": stream.max_total_bytes,
            },
        )

    def _disable_stream(self, stream: StreamState, *, reason: str) -> None:
        if stream.metadata_file is not None:
            self._write_metadata(stream, "mask_unset", {"reason": reason})
            stream.metadata_file.close()
            stream.metadata_file = None
        if stream.socket is not None:
            stream.socket.close(linger=0)
            stream.socket = None
        stream.output_dir = None

    def _write_metadata(self, stream: StreamState, event: str, payload: dict[str, Any]) -> None:
        if stream.metadata_file is None:
            return
        item = {
            "schema": "radarsmonitor.recorder.metadata.v1",
            "ts_ns": time.time_ns(),
            "stream": stream.name,
            "event": event,
            **payload,
        }
        stream.metadata_file.write(json.dumps(item, separators=(",", ":")) + "\n")
        stream.metadata_file.flush()
        stream.records_written += 1
        stream.last_write_ns = int(item["ts_ns"])

    def _drain_stream_sockets(self) -> None:
        for stream in self.streams.values():
            if stream.socket is None:
                continue
            while True:
                try:
                    frames = stream.socket.recv_multipart(flags=zmq.NOBLOCK)
                except zmq.Again:
                    break
                self._write_metadata(
                    stream,
                    "message",
                    {
                        "frame_count": len(frames),
                        "frame_sizes": [len(frame) for frame in frames],
                    },
                )

    def _write_active_ticks(self, now: float) -> None:
        if now < self._next_metadata_tick:
            return
        self._next_metadata_tick = now + 1.0
        for stream in self.streams.values():
            if stream.recording:
                self._write_metadata(stream, "heartbeat", {"records_written": stream.records_written})

    def _publish_status(self) -> None:
        recording = any(stream.recording for stream in self.streams.values())
        self.pub.status("recorder", mode="sim", state="ok" if self.initialized else "init_wait", recording=recording)
        self.pub.publish(
            "recorder/status",
            {
                "schema": "radarsmonitor.recorder.status.v1",
                "state": "recording" if recording else ("idle" if self.initialized else "init_wait"),
                "initialized": self.initialized,
                "init_error": self.init_error,
                "recording": recording,
                "streams": {name: stream.as_status() for name, stream in self.streams.items()},
                "last_mask_ack": self.last_mask_ack,
            },
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Recorder process")
    parser.add_argument("--simulate", action="store_true")
    parser.add_argument("--endpoint", default="tcp://127.0.0.1:5557")
    parser.add_argument("--connect", action="store_true")
    parser.add_argument("--pub-bind", default=os.environ.get("RADARSMONITOR_RECORDER_PUB_BIND", "tcp://*:5604"))
    parser.add_argument("--sub-connect", default=os.environ.get("RADARSMONITOR_RECORDER_SUB_CONNECT", "tcp://127.0.0.1:5603"))
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-8s %(name)s %(message)s",
    )
    if not args.simulate:
        raise SystemExit("only --simulate is implemented in this repo phase")
    proc = SimRecorderProcess(args.endpoint, connect=args.connect, pub_bind=args.pub_bind, sub_connect=args.sub_connect)
    signal.signal(signal.SIGTERM, lambda *_: proc.stop())
    signal.signal(signal.SIGINT, lambda *_: proc.stop())
    proc.loop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
