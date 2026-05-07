#!/usr/bin/env python3
from __future__ import annotations

import argparse
import logging
import signal
import time

from production.common.json_pub import JsonPublisher


LOG = logging.getLogger("radars.gpio")


class StubGpioProcess:
    def __init__(self, endpoint: str, *, connect: bool = False) -> None:
        self.running = True
        self.pub = JsonPublisher(endpoint, connect=connect)

    def loop(self) -> None:
        LOG.info("stub gpio publishing to %s", self.pub.endpoint)
        time.sleep(0.4)
        while self.running:
            self.pub.status("gpio", mode="stub", channels=8)
            self.pub.publish(
                "sys/mask",
                {"channels": {str(idx): {"enabled": True, "reason": "stub"} for idx in range(8)}},
            )
            time.sleep(1.0)

    def stop(self) -> None:
        self.running = False


def main() -> int:
    parser = argparse.ArgumentParser(description="GPIO extender process")
    parser.add_argument("--stub", action="store_true")
    parser.add_argument("--endpoint", default="tcp://127.0.0.1:5557")
    parser.add_argument("--connect", action="store_true")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-8s %(name)s %(message)s",
    )
    if not args.stub:
        raise SystemExit("only --stub is implemented in this repo phase")
    proc = StubGpioProcess(args.endpoint, connect=args.connect)
    signal.signal(signal.SIGTERM, lambda *_: proc.stop())
    signal.signal(signal.SIGINT, lambda *_: proc.stop())
    proc.loop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
