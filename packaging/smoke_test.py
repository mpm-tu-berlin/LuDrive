"""End-to-end check of a built executable against its simulated car.

    python packaging/smoke_test.py dist/hydrive-ui[.exe] [--version 0.2.0]

Starts the executable with --sim, then does what an operator does:
- loads the page and the vendored chart library
- opens the WebSocket, connects to the simulated car, switches the fuel cell
  on and sets vehicle power
- checks that telemetry shows the car driving
- presses STOP and checks that the power setpoint is back to 0

On failure it prints the executable's own log and exits non-zero.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import websockets

SIM_ADDRESS = "SIM-00:07:80:00:00:00"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def http_get(url: str, timeout: float = 60.0) -> bytes:
    """GET with retries until the server is up (a onefile exe unpacks first)."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            with urllib.request.urlopen(url, timeout=5) as r:
                return r.read()
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.5)


async def drive(ws_url: str) -> None:
    async with websockets.connect(ws_url) as ws:
        async def heartbeat():
            while True:
                await ws.send(json.dumps({"type": "hb"}))
                await asyncio.sleep(0.5)

        async def wait_for(pred, what: str, timeout: float = 20.0) -> dict:
            async def loop():
                while True:
                    m = json.loads(await ws.recv())
                    if m.get("type") == "rejected":
                        raise AssertionError(f"rejected: {m.get('msg')}")
                    if pred(m):
                        return m
            try:
                return await asyncio.wait_for(loop(), timeout)
            except TimeoutError:
                raise AssertionError(f"timed out waiting for {what}") from None

        hb = asyncio.create_task(heartbeat())
        try:
            await wait_for(lambda m: m["type"] == "hello", "hello")
            await ws.send(json.dumps({"type": "take_control"}))
            await ws.send(json.dumps({"type": "connect", "address": SIM_ADDRESS}))
            await wait_for(lambda m: m["type"] == "state" and m["link"]["status"] == "connected",
                           "link connected")
            print("connected to the simulated car")

            await ws.send(json.dumps({"type": "set", "key": "fuel_cell", "value": True}))
            await ws.send(json.dumps({"type": "set", "key": "vehicle_power_pct", "value": 50}))
            m = await wait_for(lambda m: m["type"] == "sample" and m["d"].get("speed_kmh", 0) > 0.5,
                               "the car to drive")
            print(f"driving: {m['d']['speed_kmh']:.1f} km/h, {m['d'].get('motor_rpm', 0):.0f} rpm")

            await ws.send(json.dumps({"type": "stop"}))
            await wait_for(lambda m: m["type"] == "state"
                           and m["setpoints"].get("vehicle_power_pct") == 0, "STOP")
            print("STOP: power setpoint back to 0")
        finally:
            hb.cancel()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("exe", type=Path)
    ap.add_argument("--version", help="expected version string (e.g. from the release tag)")
    args = ap.parse_args()
    exe = str(args.exe.resolve())

    out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=120)
    print(out.stdout.strip() or out.stderr.strip())
    if out.returncode != 0:
        print("--version failed", file=sys.stderr)
        return 1
    if args.version and args.version not in out.stdout + out.stderr:
        print(f"expected version {args.version}", file=sys.stderr)
        return 1

    port = free_port()
    with tempfile.TemporaryDirectory() as data, tempfile.TemporaryFile("w+") as log:
        proc = subprocess.Popen(
            [exe, "--sim", "--no-browser", "--port", str(port), "--data-dir", data],
            stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        ok = False
        try:
            base = f"http://127.0.0.1:{port}"
            page = http_get(base + "/")
            assert b"<html" in page, "index page"
            assert len(http_get(base + "/vendor/echarts.min.js")) > 100_000, "echarts"
            print("page and chart library served")
            asyncio.run(drive(f"ws://127.0.0.1:{port}/ws"))
            ok = proc.poll() is None
            if not ok:
                print("executable exited early", file=sys.stderr)
        except Exception as e:
            print(f"FAILED: {e!r}", file=sys.stderr)
        finally:
            proc.terminate()
            try:
                proc.wait(15)
            except subprocess.TimeoutExpired:
                proc.kill()
            log.seek(0)
            print("---- executable log ----\n" + log.read())
    print("smoke test passed" if ok else "smoke test FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
