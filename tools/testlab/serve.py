#!/usr/bin/env python3
"""Isolated PulseForge test-lab.

Runs the REAL ``WebServer`` (real routes) with a stub bridge and the REAL
``pulseforge/web/`` UI on a distinct port, so the mic chain's routes and UI can
be exercised over HTTP without starting the full app (which would collide with
the live instance's PipeWire nodes).

Usage:
    PULSEFORGE_CONFIG_DIR=/tmp/pf-sonar-cfg \\
      .venv/bin/python tools/testlab/serve.py --port 8795

Then:
    curl -s localhost:8795/api/mic/settings
    curl -s -X POST 'localhost:8795/api/mic/deepvqe/enabled?enabled=true'

This tool is campaign scaffolding; it is not part of the app and not shipped.
"""
from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO))

from tools.testlab.stub_bridge import StubBridge  # noqa: E402
from pulseforge.backend.web_server import WebServer  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8795)
    ap.add_argument("--host", default="127.0.0.1")
    args = ap.parse_args()

    bridge = StubBridge()
    server = WebServer(bridge, port=args.port, host=args.host)
    server.start()
    if not getattr(server, "_running", False):
        print("testlab: server failed to start", file=sys.stderr)
        return 1
    print(f"testlab: serving {REPO}/pulseforge/web on http://{args.host}:{args.port}/")
    print(f"testlab: config dir = {os.environ.get('PULSEFORGE_CONFIG_DIR', '(default!)')}")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        server.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
