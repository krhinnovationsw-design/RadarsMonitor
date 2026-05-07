#!/usr/bin/env python3
from __future__ import annotations

import argparse
import logging
import math
import os
import random
import signal
import subprocess
import sys
import time
from pathlib import Path

from production.common.json_pub import JsonPublisher


LOG = logging.getLogger("radars.radar")


class SimRadarProcess:
    def __init__(self, endpoint: str, *, connect: bool = False) -> None:
        self.running = True
        self.pub = JsonPublisher(endpoint, connect=connect)
        self.tracks = {
            inst: {
                "x": -5.0 + inst * 1.35,
                "y": 34.0 + (inst % 2) * 4.0,
                "phase": random.random() * math.tau,
            }
            for inst in range(8)
        }

    def loop(self) -> None:
        LOG.info("sim radar publishing to %s", self.pub.endpoint)
        time.sleep(0.4)
        last_status = 0.0
        while self.running:
            now = time.time()
            if now - last_status >= 1.0:
                last_status = now
                self.pub.status("radar", mode="sim", tracked_installments=8)

            for inst, target in self.tracks.items():
                target["phase"] += 0.04
                target["y"] = max(8.0, target["y"] - 0.018)
                x = target["x"] + math.sin(target["phase"]) * 0.9
                y = target["y"]
                rng = math.sqrt(x * x + y * y)
                track = {
                    "id": f"sim-{inst}",
                    "x": round(x, 2),
                    "y": round(y, 2),
                    "range": round(rng, 1),
                    "doppler": -0.18,
                    "class": "h",
                    "conf": 0.88,
                }
                self.pub.publish(
                    f"radar/{inst}/tracks",
                    {"corner": inst // 2, "installment": inst, "channel": inst, "tracks": [track]},
                )
                if rng < 24:
                    self.pub.publish(
                        "alert/event",
                        {
                            "track_id": f"sim-{inst}",
                            "corner": inst // 2,
                            "installment": inst,
                            "range_m": round(rng, 1),
                            "x_m": round(x, 2),
                            "y_m": round(y, 2),
                            "conf": 0.9,
                            "sources": ["radar", "day"],
                            "severity": "CRITICAL" if rng < 10 else "WARNING",
                        },
                    )
            time.sleep(0.1)

    def stop(self) -> None:
        self.running = False


def main() -> int:
    parser = argparse.ArgumentParser(description="Radar process")
    parser.add_argument("--simulate", action="store_true", help="run the local radar simulator")
    parser.add_argument("--endpoint", default="tcp://127.0.0.1:5557")
    parser.add_argument("--connect", action="store_true")
    parser.add_argument("--binary", default=os.environ.get("RADARSMONITOR_RADAR_BINARY", ""), help="real C++ radar binary")
    parser.add_argument("--binary-arg", action="append", default=[], help="argument forwarded to the real radar binary")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-8s %(name)s %(message)s",
    )
    if not args.simulate:
        binary = Path(args.binary).expanduser() if args.binary else None
        if binary is None or not binary.exists():
            raise SystemExit(f"real radar binary not found: {args.binary or '<unset>'}")
        command = [str(binary.resolve()), *args.binary_arg]
        LOG.info("starting real radar binary: %s", command)
        proc = subprocess.Popen(command, start_new_session=True)

        def stop_real(*_: object) -> None:
            if proc.poll() is None:
                proc.terminate()

        signal.signal(signal.SIGTERM, stop_real)
        signal.signal(signal.SIGINT, stop_real)
        try:
            return int(proc.wait())
        except KeyboardInterrupt:
            stop_real()
            return int(proc.wait(timeout=4.0))
    proc = SimRadarProcess(args.endpoint, connect=args.connect)
    signal.signal(signal.SIGTERM, lambda *_: proc.stop())
    signal.signal(signal.SIGINT, lambda *_: proc.stop())
    proc.loop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
