#!/usr/bin/env python3
from __future__ import annotations

import argparse
import logging
import time

from production.common.zmq_proto import ZmqProtoComm
from production.manager.control_messages import wrap
from production.proto import communication_pb2 as pb


LOG = logging.getLogger("control.stub")


def _ack(case: str) -> pb.Message:
    if case == "radar":
        return wrap("radar_init_res", pb.RadarInitResponse(success=True))
    return wrap("recorder_init_res", pb.RecorderInitResponse(success=True))


def _mask_ack() -> pb.Message:
    return wrap("recorder_record_mask_res", pb.RecorderRecordMaskResponse(success=True))


def _pong() -> pb.Message:
    return wrap("heartbeat_pong")


def main() -> int:
    parser = argparse.ArgumentParser(description="Phase 3 protobuf control-plane stub child")
    parser.add_argument("--kind", choices=("radar", "recorder"), required=True)
    parser.add_argument("--pub-bind", required=True)
    parser.add_argument("--sub-connect", required=True)
    parser.add_argument("--timeout-sec", type=float, default=8.0)
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-8s %(name)s %(message)s",
    )
    comm = ZmqProtoComm(pub_bind=args.pub_bind, sub_connect=args.sub_connect)
    init_req_case = "radar_init_client_req" if args.kind == "radar" else "recorder_init_client_req"
    init_res_case = "radar_init_req" if args.kind == "radar" else "recorder_init_req"
    comm.subscribe(init_res_case)
    comm.subscribe("heartbeat_ping")
    if args.kind == "recorder":
        comm.subscribe("recorder_record_mask")
    else:
        comm.subscribe("radar_toggle_id")

    request = wrap(init_req_case)
    deadline = time.monotonic() + args.timeout_sec
    next_init = 0.0
    init_seen = False
    mask_seen = False
    while time.monotonic() < deadline:
        now = time.monotonic()
        if not init_seen and now >= next_init:
            comm.send(request)
            next_init = now + 0.5
        envelope = comm.recv_nowait()
        if envelope is None:
            time.sleep(0.02)
            continue
        LOG.info("received %s", envelope.payload_case)
        if envelope.payload_case == init_res_case:
            init_seen = True
            comm.send(_ack(args.kind))
            print(f"{args.kind}:init-ok", flush=True)
            if args.kind == "radar":
                return 0
        elif envelope.payload_case == "heartbeat_ping":
            comm.send(_pong())
        elif envelope.payload_case == "recorder_record_mask":
            mask_seen = True
            comm.send(_mask_ack())
            print("recorder:mask-ok", flush=True)
            return 0
        elif envelope.payload_case == "radar_toggle_id":
            print("radar:toggle-ok", flush=True)
            return 0
    if args.kind == "recorder" and init_seen and not mask_seen:
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
