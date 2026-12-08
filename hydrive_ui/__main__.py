"""`hydrive-ui` - start the HyDrive Control Suite web UI.

    uv run hydrive-ui              # real car via the OS Bluetooth stack
    uv run hydrive-ui --sim        # simulated car, no hardware needed
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import threading
import webbrowser
from pathlib import Path

import uvicorn

from . import __version__
from .controller import Controller
from .server import create_app
from .sim import SIM_ADDRESS, SimCar


def _default_data_dir() -> Path:
    # Same place the original used: Documents/HyDrive/Save
    return Path.home() / "Documents" / "HyDrive" / "Save"


def build_controller(args: argparse.Namespace) -> Controller:
    scan_timeout = getattr(args, "scan_timeout", 8.0)
    if args.sim:
        scan_timeout = 2.0
        async def open_link(_address):
            return SimCar(on_bench=not args.sim_off_bench)

        async def scan(on_update):
            # pretend to scan, so the UI's progress display can be tried out
            car = {"address": SIM_ADDRESS, "legacy_id": "000000800700", "rssi": -42,
                   "name": "EtudeCar (simulated)", "likely_car": True}
            await asyncio.sleep(0.6)
            on_update([car])
            await asyncio.sleep(scan_timeout - 0.6)
            return [car]
    else:
        from hydrive.ble import HyDriveCar, find_car
        from hydrive.ble import scan as ble_scan

        async def open_link(address):
            device = await find_car(address or args.address, timeout=args.scan_timeout)
            return HyDriveCar(device, write_uuid=args.write_uuid, read_uuid=args.read_uuid)

        def as_dicts(cars):
            return [{"address": c.device.address, "legacy_id": c.legacy_id, "rssi": c.rssi,
                     "name": c.name, "likely_car": c.likely_car} for c in cars if c.likely_car]

        async def scan(on_update):
            cars = await ble_scan(timeout=scan_timeout,
                                  on_update=lambda found: on_update(as_dicts(found)))
            return as_dicts(cars)

    return Controller(open_link=open_link, scan=scan, data_dir=args.data_dir,
                      deadman_s=args.deadman, simulated=args.sim, scan_timeout_s=scan_timeout)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="hydrive-ui", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sim", action="store_true", help="simulate the car (no Bluetooth)")
    ap.add_argument("--sim-off-bench", action="store_true",
                    help="simulated car is not on the test bench")
    ap.add_argument("--host", default="127.0.0.1",
                    help="bind address; use 0.0.0.0 to allow other devices on the network "
                         "(default: this computer only)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--address", help="car address (MAC, old-UI ID or macOS UUID) used when the "
                                      "UI connects without picking a car")
    ap.add_argument("--write-uuid", help="command characteristic UUID (macOS, see discover)")
    ap.add_argument("--read-uuid", help="telemetry characteristic UUID (macOS, see discover)")
    ap.add_argument("--scan-timeout", type=float, default=8.0)
    ap.add_argument("--deadman", type=float, default=2.0,
                    help="seconds without heartbeat from the controlling browser before "
                         "motion is stopped (default 2)")
    ap.add_argument("--data-dir", type=Path, default=_default_data_dir(),
                    help="where measurements are saved (default ~/Documents/HyDrive/Save)")
    ap.add_argument("--no-browser", action="store_true", help="do not open a browser")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    app = create_app(build_controller(args))
    url = f"http://{'localhost' if args.host in ('127.0.0.1', '0.0.0.0') else args.host}:{args.port}/"
    print(f"HyDrive Control Suite {__version__}: {url}" + ("  (simulated car)" if args.sim else ""))
    if args.host == "0.0.0.0":
        print("Reachable from other devices on this network. Only one browser at a time can "
              "control the car; everyone can press STOP.")
    if not args.no_browser:
        threading.Timer(1.0, webbrowser.open, args=(url,)).start()
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning",
                ws_ping_interval=5.0, ws_ping_timeout=5.0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
