#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import logging
import math
import random
import signal
import time

import zmq

LOG = logging.getLogger("radars.sim")


class SimServer:
    def __init__(self, endpoint: str, connect: bool = False) -> None:
        self.endpoint = endpoint
        self.running = True
        self.ctx = zmq.Context.instance()
        self.pub = self.ctx.socket(zmq.PUB)
        if connect:
            self.pub.connect(endpoint)
        else:
            self.pub.bind(endpoint)
        self.tracks = {
            inst: {
                "x": -5.0 + inst * 1.35,
                "y": 34.0 + (inst % 2) * 4.0,
                "phase": random.random() * 6.28,
            }
            for inst in range(8)
        }

    def publish(self, topic: str, payload: dict) -> None:
        payload.setdefault("ts_ns", time.time_ns())
        self.pub.send_multipart([topic.encode(), json.dumps(payload, separators=(",", ":")).encode()])

    def loop(self) -> None:
        LOG.info("Sim publisher on %s", self.endpoint)
        time.sleep(0.4)
        last_health = 0.0
        while self.running:
            now = time.time()
            self.publish("motion/state", {"state": "PARKED", "vote": {"stationary": 5, "moving": 0, "timeout": 0, "total": 5}})
            if now - last_health > 1.0:
                last_health = now
                self.publish("sys/health", {
                    "cpu_pct": 18,
                    "gpu_pct": 42,
                    "temp_ext_c": 39,
                    "temp_soc_c": 51,
                    "disk_used_pct": 22,
                    "recording": False,
                    "processes": {"sim": "ok", "video-router": "raw-fallback"},
                })
                self.publish("video/health", {"streams": [
                    {"stream_id": i, "raw_ok": True, "infer_ok": False, "reason": "sim_raw_only"}
                    for i in range(16)
                ]})
            for inst, t in self.tracks.items():
                t["phase"] += 0.04
                t["y"] = max(8.0, t["y"] - 0.018)
                x = t["x"] + math.sin(t["phase"]) * 0.9
                y = t["y"]
                rng = math.sqrt(x * x + y * y)
                track = {"id": f"sim-{inst}", "x": round(x, 2), "y": round(y, 2), "range": round(rng, 1), "class": "h", "conf": 0.88}
                self.publish(f"radar/{inst}/tracks", {"corner": inst // 2, "installment": inst, "tracks": [track]})
                if rng < 24:
                    self.publish("alert/event", {
                        "track_id": f"sim-{inst}",
                        "corner": inst // 2,
                        "installment": inst,
                        "range_m": round(rng, 1),
                        "x_m": round(x, 2),
                        "y_m": round(y, 2),
                        "conf": 0.9,
                        "sources": ["radar", "day"],
                        "severity": "CRITICAL" if rng < 10 else "WARNING",
                    })
            time.sleep(0.1)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--endpoint", default="tcp://127.0.0.1:5557")
    parser.add_argument("--connect", action="store_true", help="connect to an existing manager ingress instead of binding")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()
    logging.basicConfig(level=getattr(logging, args.log_level.upper(), logging.INFO),
                        format="%(asctime)s %(levelname)-8s %(name)s %(message)s")
    sim = SimServer(args.endpoint, connect=args.connect)
    signal.signal(signal.SIGTERM, lambda *_: setattr(sim, "running", False))
    signal.signal(signal.SIGINT, lambda *_: setattr(sim, "running", False))
    sim.loop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
