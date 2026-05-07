#!/usr/bin/env python3
from __future__ import annotations

import argparse
import logging
import signal
import time

from production.common.json_pub import JsonPublisher


LOG = logging.getLogger("radars.motion")


class SimMotionProcess:
    def __init__(self, endpoint: str, *, connect: bool = False) -> None:
        self.running = True
        self.pub = JsonPublisher(endpoint, connect=connect)

    def loop(self) -> None:
        LOG.info("sim motion publishing to %s", self.pub.endpoint)
        time.sleep(0.4)
        last_status = 0.0
        while self.running:
            now = time.time()
            self.pub.publish(
                "motion/state",
                {"state": "PARKED", "vote": {"stationary": 5, "moving": 0, "timeout": 0, "total": 5}},
            )
            if now - last_status >= 1.0:
                last_status = now
                self.pub.status("motion", mode="sim", state="ok", motion_state="PARKED")
            time.sleep(0.2)

    def stop(self) -> None:
        self.running = False


def main() -> int:
    parser = argparse.ArgumentParser(description="Motion/IMU process")
    parser.add_argument("--simulate", action="store_true")
    parser.add_argument("--endpoint", default="tcp://127.0.0.1:5557")
    parser.add_argument("--connect", action="store_true")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-8s %(name)s %(message)s",
    )
    if not args.simulate:
        raise SystemExit("only --simulate is implemented in this repo phase")
    proc = SimMotionProcess(args.endpoint, connect=args.connect)
    signal.signal(signal.SIGTERM, lambda *_: proc.stop())
    signal.signal(signal.SIGINT, lambda *_: proc.stop())
    proc.loop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
