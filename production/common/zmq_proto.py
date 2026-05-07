"""Helpers for the team protobuf-over-ZMQ control envelope.

The team C++ transport sends two ZMQ frames:

    [4-byte big-endian payload field number][serialized Message protobuf]

The payload field number is the field number of the active member of the
`Message.payload` oneof in `communication.proto`.

This module intentionally does not import generated protobuf code directly.
Callers pass the generated Message class or an instance when they have it.
That keeps Phase 1 useful even before protoc output exists in this repo.
"""

from __future__ import annotations

import struct
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable

try:
    import zmq
except Exception:  # pragma: no cover - keeps helpers importable without pyzmq
    zmq = None


PREFIX_LEN = 4
ZMQ_SUBSCRIBE = zmq.SUBSCRIBE if zmq is not None else 6
ZMQ_UNSUBSCRIBE = zmq.UNSUBSCRIBE if zmq is not None else 7
ZMQ_SNDMORE = zmq.SNDMORE if zmq is not None else 2


class ProtoEnvelopeError(ValueError):
    """Raised when a protobuf control envelope cannot be encoded/decoded."""


@dataclass(frozen=True)
class DecodedEnvelope:
    """Decoded ZMQ protobuf envelope."""

    opcode: int
    payload_case: str | None
    message: Any


def default_message_type() -> Any:
    """Return this repo's generated protobuf Message type."""

    from production.proto import communication_pb2 as pb

    return pb.Message


def payload_field_numbers(message_type_or_instance: Any) -> dict[str, int]:
    """Return `{payload_case: field_number}` for a generated Message type.

    The generated protobuf class must have a `payload` oneof. This matches the
    team `radar_manager.Message` envelope.
    """

    descriptor = getattr(message_type_or_instance, "DESCRIPTOR", None)
    if descriptor is None:
        descriptor = getattr(type(message_type_or_instance), "DESCRIPTOR", None)
    if descriptor is None:
        raise ProtoEnvelopeError("protobuf Message type has no DESCRIPTOR")

    oneofs = getattr(descriptor, "oneofs_by_name", {})
    payload = oneofs.get("payload")
    if payload is None:
        raise ProtoEnvelopeError("protobuf Message type has no 'payload' oneof")
    return {field.name: int(field.number) for field in payload.fields}


def payload_case_for_opcode(message_type_or_instance: Any, opcode: int) -> str | None:
    """Return the payload case name for an opcode, if known."""

    for name, number in payload_field_numbers(message_type_or_instance).items():
        if number == int(opcode):
            return name
    return None


def opcode_prefix(opcode: int) -> bytes:
    """Encode a protobuf payload field number as the ZMQ topic prefix."""

    if int(opcode) <= 0:
        raise ProtoEnvelopeError(f"opcode must be positive, got {opcode!r}")
    return struct.pack(">I", int(opcode))


def prefix_to_opcode(prefix: bytes) -> int:
    """Decode a 4-byte ZMQ topic prefix into a protobuf payload field number."""

    if len(prefix) != PREFIX_LEN:
        raise ProtoEnvelopeError(f"opcode prefix must be {PREFIX_LEN} bytes, got {len(prefix)}")
    return int(struct.unpack(">I", prefix)[0])


def active_payload_case(message: Any) -> str:
    """Return the active `payload` oneof case for a generated Message instance."""

    which = getattr(message, "WhichOneof", None)
    if which is None:
        raise ProtoEnvelopeError("protobuf Message instance has no WhichOneof()")
    case = which("payload")
    if not case:
        raise ProtoEnvelopeError("cannot send protobuf Message with no payload set")
    return str(case)


def message_opcode(message: Any) -> int:
    """Return the opcode for the active payload of a generated Message."""

    case = active_payload_case(message)
    numbers = payload_field_numbers(message)
    try:
        return numbers[case]
    except KeyError as exc:
        raise ProtoEnvelopeError(f"unknown payload case {case!r}") from exc


def serialize_envelope(message: Any) -> tuple[bytes, bytes]:
    """Return `(prefix, body)` frames for a generated protobuf Message."""

    serializer = getattr(message, "SerializeToString", None)
    if serializer is None:
        raise ProtoEnvelopeError("protobuf Message instance has no SerializeToString()")
    return opcode_prefix(message_opcode(message)), serializer()


def parse_envelope(prefix: bytes, body: bytes, message_type: Any) -> DecodedEnvelope:
    """Parse ZMQ envelope frames into a generated protobuf Message instance."""

    opcode = prefix_to_opcode(prefix)
    msg = message_type()
    parser = getattr(msg, "ParseFromString", None)
    if parser is None:
        raise ProtoEnvelopeError("protobuf Message type has no ParseFromString()")
    parser(body)
    return DecodedEnvelope(
        opcode=opcode,
        payload_case=payload_case_for_opcode(message_type, opcode),
        message=msg,
    )


def subscribe_payload(socket: Any, message_type: Any, payload_case: str) -> None:
    """Subscribe a ZMQ SUB socket to one payload case."""

    numbers = payload_field_numbers(message_type)
    if payload_case not in numbers:
        raise ProtoEnvelopeError(f"unknown payload case {payload_case!r}")
    socket.setsockopt(ZMQ_SUBSCRIBE, opcode_prefix(numbers[payload_case]))


def unsubscribe_payload(socket: Any, message_type: Any, payload_case: str) -> None:
    """Unsubscribe a ZMQ SUB socket from one payload case."""

    numbers = payload_field_numbers(message_type)
    if payload_case not in numbers:
        raise ProtoEnvelopeError(f"unknown payload case {payload_case!r}")
    socket.setsockopt(ZMQ_UNSUBSCRIBE, opcode_prefix(numbers[payload_case]))


def send_envelope(socket: Any, message: Any, flags: int = 0) -> None:
    """Send a generated protobuf Message using the team multipart framing."""

    prefix, body = serialize_envelope(message)
    socket.send(prefix, flags=flags | ZMQ_SNDMORE)
    socket.send(body, flags=flags)


def recv_envelope(socket: Any, message_type: Any, flags: int = 0) -> DecodedEnvelope:
    """Receive and parse a generated protobuf Message from a ZMQ socket."""

    prefix = socket.recv(flags=flags)
    body = socket.recv(flags=flags)
    return parse_envelope(prefix, body, message_type)


class ZmqProtoComm:
    """Small PUB/SUB wrapper for the team protobuf control framing."""

    def __init__(
        self,
        *,
        pub_bind: str | None = None,
        pub_connect: str | None = None,
        sub_bind: str | None = None,
        sub_connect: str | None = None,
        message_type: Any | None = None,
        context: Any | None = None,
    ) -> None:
        if zmq is None:
            raise ProtoEnvelopeError("pyzmq is required for ZmqProtoComm")
        self.message_type = message_type or default_message_type()
        self.ctx = context or zmq.Context.instance()
        self.pub = self.ctx.socket(zmq.PUB)
        self.sub = self.ctx.socket(zmq.SUB)
        if pub_bind:
            self.pub.bind(pub_bind)
        if pub_connect:
            self.pub.connect(pub_connect)
        if sub_bind:
            self.sub.bind(sub_bind)
        if sub_connect:
            self.sub.connect(sub_connect)

    def subscribe(self, payload_case: str) -> None:
        subscribe_payload(self.sub, self.message_type, payload_case)

    def subscribe_many(self, payload_cases: Iterable[str]) -> None:
        for payload_case in payload_cases:
            self.subscribe(payload_case)

    def unsubscribe(self, payload_case: str) -> None:
        unsubscribe_payload(self.sub, self.message_type, payload_case)

    def send(self, message: Any) -> None:
        send_envelope(self.pub, message)

    def send_case(self, payload_case: str, payload: Any | None = None) -> Any:
        message = self.message_type()
        target = getattr(message, payload_case)
        if payload is None:
            target.SetInParent()
        else:
            target.CopyFrom(payload)
        self.send(message)
        return message

    def recv(self, flags: int = 0) -> DecodedEnvelope:
        return recv_envelope(self.sub, self.message_type, flags=flags)

    def recv_nowait(self) -> DecodedEnvelope | None:
        try:
            return self.recv(flags=zmq.NOBLOCK)
        except zmq.Again:
            return None

    def drain(self, handler: Callable[[DecodedEnvelope], None]) -> int:
        count = 0
        while True:
            envelope = self.recv_nowait()
            if envelope is None:
                return count
            handler(envelope)
            count += 1

    def retry_request(
        self,
        request: Any,
        *,
        response_case: str,
        timeout_sec: float = 5.0,
        interval_sec: float = 0.5,
        on_message: Callable[[DecodedEnvelope], None] | None = None,
    ) -> DecodedEnvelope | None:
        """Send a request repeatedly until a matching response arrives."""

        deadline = time.monotonic() + timeout_sec
        next_send = 0.0
        while time.monotonic() < deadline:
            now = time.monotonic()
            if now >= next_send:
                self.send(request)
                next_send = now + interval_sec
            envelope = self.recv_nowait()
            if envelope is None:
                time.sleep(0.02)
                continue
            if on_message is not None:
                on_message(envelope)
            if envelope.payload_case == response_case:
                return envelope
        return None

    def close(self) -> None:
        self.pub.close(linger=0)
        self.sub.close(linger=0)
