#!/usr/bin/env python3
"""HyDrive BLE demo: talk to the car through the OS Bluetooth stack.

  python demo_motor.py discover                 # list devices, dump the car's GATT table
  python demo_motor.py monitor  [--address A]   # print telemetry
  python demo_motor.py cycle    [--address A]   # motor on/off every 2 s
  python demo_motor.py cycle --dry-run          # same, without hardware

SAFETY: put the car on the test bench / lift the drive wheels before `cycle`.
If the Bluetooth link drops, the car keeps executing its LAST command (there
is no documented failsafe): be ready to switch the car off.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import time

from hydrive.ble import (HyDriveCar, HyDriveError, LinkLost, dump_gatt,
                         find_car, scan)
from hydrive.protocol import Command, Telemetry

MAX_POWER_PCT = 99  # manual p85: car motor duty "0…99 %"
KEEPALIVE_S = 0.5   # re-send the current command this often


def stop_command() -> Command:
    """All outputs off. Identical to the original app's default packet."""
    return Command()


def drive_command(power_pct: float, source: str) -> Command:
    return Command(
        fuel_cell=source in ("fc", "both"),
        supercap=source in ("sc", "both"),
        vehicle_power_pct=power_pct,
    )


class DryRunCar:
    """Stand-in for HyDriveCar that prints what would be sent."""

    def __init__(self) -> None:
        self.link_lost = asyncio.Event()
        self._n = 0

    async def __aenter__(self):
        print("[dry-run] pretending to be connected")
        return self

    async def __aexit__(self, *exc):
        print("[dry-run] disconnected")

    async def send(self, cmd: Command) -> bytes:
        payload = cmd.encode()
        print(f"[dry-run] write {payload.hex(' ')}")
        return payload

    async def read_telemetry(self) -> Telemetry:
        self._n += 1
        raw = bytearray(47)
        raw[0:2] = self._n.to_bytes(2, "little")
        raw[13] = 1
        raw[14:16] = (3900).to_bytes(2, "little", signed=True)
        return Telemetry.decode(bytes(raw))


async def connect_car(args) -> HyDriveCar:
    if args.dry_run:
        return DryRunCar()  # type: ignore[return-value]
    print("Scanning for the car ...")
    device = await find_car(args.address, timeout=args.scan_timeout)
    print(f"Found {device.name or '?'} at {device.address}; connecting ...")
    return HyDriveCar(device, write_uuid=args.write_uuid, read_uuid=args.read_uuid)


# -- subcommands -------------------------------------------------------------

async def cmd_discover(args) -> int:
    found = await scan(timeout=args.scan_timeout)
    if not found:
        print("No BLE devices seen. Is Bluetooth on and the car switched on?")
        return 1
    macos = sys.platform == "darwin"
    print(f"  {'address (use with --address)':38s} {'old-UI ID':12s} {'rssi':>5s}  name")
    for c in found:
        legacy = c.legacy_id or ("(hidden)" if macos else "")
        mark = "*" if c.likely_car else " "
        print(f"{mark} {c.device.address:38s} {legacy:12s} "
              f"{c.rssi if c.rssi is not None else '':>5}  {c.name or ''}")
        if args.verbose and c.manufacturer_data:
            for cid, data in c.manufacturer_data.items():
                print(f"{'':40s} mfr 0x{cid:04X}: {data.hex(' ')}")
    print("* = likely the car (name match or Bluegiga MAC 00:07:80:…). "
          "Old-UI ID = address as shown by HyDrive Control Suite.")
    if macos:
        print("macOS hides hardware addresses: the old-UI ID cannot be shown here. Hold the car "
              "close to the Mac (strongest RSSI) or check the name to pick it out.")
    if args.address:
        target = await find_car(args.address, timeout=args.scan_timeout)
    else:
        target = found[0].device if found[0].likely_car else None
    if target is None:
        print("\nNo device looks like the car. Re-run with --address <address> "
              "to dump its GATT table.")
        return 0
    print(f"\nGATT table of {getattr(target, 'address', target)}:")
    print(await dump_gatt(target))
    print("\nPin the UUIDs marked COMMAND/TELEMETRY with --write-uuid/--read-uuid "
          "(required on macOS, which hides ATT handles).")
    return 0


async def cmd_monitor(args) -> int:
    car = await connect_car(args)
    async with car:
        print("Connected. Reading telemetry (Ctrl+C to stop).")
        while True:
            t = await car.read_telemetry()
            print(t.summary())
            if args.verbose:
                print("   raw:", t.raw.hex(" "))
                print("   provisional:", t.provisional)
            await asyncio.sleep(args.interval)


async def _send_stop(car) -> bool:
    for attempt in range(3):
        try:
            await car.send(stop_command())
            return True
        except HyDriveError as e:
            print(f"  stop attempt {attempt + 1} failed: {e}", file=sys.stderr)
            if isinstance(e, LinkLost):
                break
            await asyncio.sleep(0.3)
    return False


async def cmd_cycle(args) -> int:
    power = max(0.0, min(float(MAX_POWER_PCT), args.power))
    if power != args.power:
        print(f"Power clamped to {power:.0f} % (allowed 0..{MAX_POWER_PCT}).")

    if not args.dry_run and not args.yes:
        print("SAFETY: the drive wheels must be on the test bench rollers or off the ground,\n"
              "and you must be able to reach the car's power switch.")
        if input("Type 'yes' to continue: ").strip().lower() != "yes":
            print("Aborted.")
            return 1

    car = await connect_car(args)
    async with car:
        print(f"Connected. Cycling motor {power:.0f} % <-> 0 % every {args.period:g} s "
              f"(source: {args.source}). Ctrl+C to stop.")
        motor_on = False
        toggles = 0
        next_toggle = time.monotonic()
        try:
            while args.cycles <= 0 or toggles < 2 * args.cycles:
                now = time.monotonic()
                if now >= next_toggle:
                    motor_on = not motor_on
                    toggles += 1
                    next_toggle = now + args.period
                    print(f"{'MOTOR ON ' if motor_on else 'MOTOR OFF'}  "
                          f"({power if motor_on else 0:.0f} %)")
                cmd = drive_command(power if motor_on else 0.0, args.source)
                # Resend every tick: makes the state robust against a missed write.
                await car.send(cmd)
                if not args.no_telemetry:
                    try:
                        t = await car.read_telemetry()
                        print("   ", t.summary())
                    except HyDriveError as e:
                        if isinstance(e, LinkLost):
                            raise
                        print(f"    telemetry: {e}")
                    except ValueError as e:  # unexpected length/format
                        print(f"    telemetry decode: {e}")
                await asyncio.sleep(min(KEEPALIVE_S, max(0.0, next_toggle - time.monotonic())))
        finally:
            print("Stopping motor ...")
            if await _send_stop(car):
                print("Motor stopped (all outputs off).")
            else:
                print("!!! COULD NOT CONFIRM STOP - SWITCH THE CAR OFF NOW !!!", file=sys.stderr)
    return 0


# -- main --------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp):
        sp.add_argument("--address", help="car address: MAC (00:07:80:7F:03:73), old-UI ID (73037F800700), or the UUID macOS shows")
        sp.add_argument("--write-uuid", help="command characteristic UUID (see `discover`)")
        sp.add_argument("--read-uuid", help="telemetry characteristic UUID (see `discover`)")
        sp.add_argument("--scan-timeout", type=float, default=10.0)
        sp.add_argument("--dry-run", action="store_true", help="no hardware; print packets")

    sp = sub.add_parser("discover", help="scan and dump the car's GATT table")
    common(sp)
    sp = sub.add_parser("monitor", help="print telemetry")
    common(sp)
    sp.add_argument("--interval", type=float, default=0.5)
    sp = sub.add_parser("cycle", help="toggle the motor on/off")
    common(sp)
    sp.add_argument("--power", type=float, default=30.0, help="vehicle power %% when on (default 30)")
    sp.add_argument("--period", type=float, default=2.0, help="seconds per on/off phase (default 2)")
    sp.add_argument("--cycles", type=int, default=0, help="number of on/off cycles; 0 = until Ctrl+C")
    sp.add_argument("--source", choices=("fc", "sc", "both", "none"), default="fc",
                    help="power source to enable: fuel cell (default, as in the manual), supercap, both, none")
    sp.add_argument("--no-telemetry", action="store_true", help="don't poll telemetry")
    sp.add_argument("--yes", action="store_true", help="skip the safety confirmation")

    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")
    handler = {"discover": cmd_discover, "monitor": cmd_monitor, "cycle": cmd_cycle}[args.cmd]
    try:
        return asyncio.run(handler(args))
    except KeyboardInterrupt:
        print("\nInterrupted.")
        return 130
    except HyDriveError as e:
        print(f"\nERROR: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
