"""BLE transport for the HyDrive car using the operating system's Bluetooth
stack (via bleak): no BLED112 dongle needed.

Design goals, in contrast to the original LabVIEW/BLED112 implementation:

* Every failure raises a HyDriveError subclass whose message says what went
  wrong AND what to try next.
* Characteristics are resolved once after connecting and reported clearly.
  macOS hides ATT handles, so UUIDs can be pinned explicitly (--write-uuid /
  --read-uuid) after running `discover` once.
* Connection loss is detected (disconnected callback) and surfaced
  immediately instead of silently timing out later.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Callable
from dataclasses import dataclass

from bleak import BleakClient, BleakScanner
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from bleak.exc import BleakBluetoothNotAvailableError, BleakError

from .address import (is_bluegiga, is_mac, is_os_uuid, legacy_from_mac,
                      normalize_user_address)
from .protocol import COMMAND_HANDLE, COMMAND_LENGTH, TELEMETRY_HANDLE, Command, Telemetry

log = logging.getLogger(__name__)

# The car advertises as "EtudeCar" (confirmed on hardware). The original app
# ignored names and picked cars by address + RSSI. Every car has the same name,
# so with several cars in a room use --address. The looser hints are a fallback
# in case a firmware variant uses a different name.
CAR_NAME = "EtudeCar"
NAME_HINTS = ("etudecar", "etude", "hydrive", "heliocentris")


class HyDriveError(Exception):
    """Base class: str(e) is meant to be shown to the user as-is."""


class BluetoothUnavailable(HyDriveError):
    pass


class CarNotFound(HyDriveError):
    pass


class ConnectFailed(HyDriveError):
    pass


class CharacteristicMissing(HyDriveError):
    pass


class LinkLost(HyDriveError):
    pass


class WriteFailed(HyDriveError):
    pass


class ReadFailed(HyDriveError):
    pass


def _platform_hint() -> str:
    if sys.platform == "darwin":
        return ("On macOS, check System Settings > Privacy & Security > Bluetooth and allow "
                "your terminal/IDE to use Bluetooth.")
    if sys.platform.startswith("linux"):
        return ("On Linux, check `bluetoothctl show` (Powered: yes) and that bluetoothd is "
                "running and your user may access D-Bus/Bluetooth.")
    if sys.platform == "win32":
        return "On Windows, check Settings > Bluetooth & devices: Bluetooth must be On."
    return ""


@dataclass
class FoundCar:
    device: BLEDevice
    rssi: int | None
    name: str | None
    manufacturer_data: dict[int, bytes]

    @property
    def mac(self) -> str | None:
        """Real MAC address; None on macOS (CoreBluetooth hides it)."""
        return self.device.address.upper() if is_mac(self.device.address) else None

    @property
    def legacy_id(self) -> str | None:
        """Address as the old HyDrive Control Suite displayed it."""
        return legacy_from_mac(self.mac) if self.mac else None

    @property
    def likely_car(self) -> bool:
        return _name_matches(self.name) or is_bluegiga(self.mac)


def _name_matches(name: str | None) -> bool:
    return any(h in (name or "").lower() for h in NAME_HINTS)


def _looks_like_car(device: BLEDevice, adv: AdvertisementData) -> bool:
    # The car's radio is a Bluegiga module (OUI 00:07:80); usable where the OS
    # exposes MAC addresses (Linux, Windows).
    return _name_matches(adv.local_name or device.name) or is_bluegiga(device.address)


def _sorted_cars(cars) -> list[FoundCar]:
    return sorted(cars, key=lambda c: (not c.likely_car, -(c.rssi if c.rssi is not None else -127)))


async def scan(timeout: float = 8.0,
               on_update: Callable[[list[FoundCar]], None] | None = None) -> list[FoundCar]:
    """Scan for `timeout` seconds; return all advertising devices, likely cars first.

    on_update, if given, is called with the list so far whenever a device is
    seen, so a UI can show results while the scan is still running.
    """
    seen: dict[str, FoundCar] = {}

    def detected(d: BLEDevice, a: AdvertisementData) -> None:
        prev = seen.get(d.address)
        # the name may come only in some packets (scan response): keep it
        name = a.local_name or d.name or (prev.name if prev else None)
        mfr = dict(a.manufacturer_data) or (prev.manufacturer_data if prev else {})
        seen[d.address] = FoundCar(d, a.rssi, name, mfr)
        if on_update:
            on_update(_sorted_cars(seen.values()))

    try:
        async with BleakScanner(detection_callback=detected):
            await asyncio.sleep(timeout)
    except BleakBluetoothNotAvailableError as e:
        raise BluetoothUnavailable(f"Bluetooth is not available: {e}. {_platform_hint()}") from e
    except BleakError as e:
        raise BluetoothUnavailable(f"Bluetooth scan failed: {e}. {_platform_hint()}") from e
    return _sorted_cars(seen.values())


async def find_car(address: str | None, timeout: float = 10.0) -> BLEDevice:
    """Find the car by MAC, old-UI ID, macOS UUID, or by name/vendor hint."""
    if address:
        try:
            wanted = normalize_user_address(address)
        except ValueError as e:
            raise CarNotFound(str(e)) from e
        if sys.platform == "darwin" and not is_os_uuid(wanted):
            raise CarNotFound(
                f"{address} is a hardware address, but macOS never reveals hardware addresses to "
                "apps: it shows a per-Mac UUID instead. Run `discover`, identify the car (name, "
                "RSSI when you hold it close, or the GATT dump), and pass that UUID to --address.")
        address = wanted
    try:
        if address:
            dev = await BleakScanner.find_device_by_address(address, timeout=timeout)
            if dev is None:
                raise CarNotFound(
                    f"No device with address {address} seen within {timeout:.0f}s. Is the car "
                    "switched on (car LED 'BT' blinking green)? Is it in range? Is another "
                    "program (e.g. the old HyDrive Control Suite) connected to it? A BLE "
                    "peripheral stops advertising while it has a connection.")
            return dev
    except BleakBluetoothNotAvailableError as e:
        raise BluetoothUnavailable(f"Bluetooth is not available: {e}. {_platform_hint()}") from e

    # No address given: scan for the full window so we see EVERY car. All cars
    # are named "EtudeCar", so silently taking the first one could start the
    # motor of somebody else's car.
    cars = [c for c in await scan(timeout=timeout) if c.likely_car]
    if not cars:
        raise CarNotFound(
            f"No device named {CAR_NAME!r} (or, on Linux/Windows, with a Bluegiga MAC "
            f"00:07:80:…) was seen within {timeout:.0f}s. Check that the car is on (car LED "
            "'BT' blinking green), in range, and not connected to another program (a connected "
            "car stops advertising). `discover` lists everything nearby.")
    if len(cars) > 1:
        listing = "\n".join(
            f"  {c.device.address}  old-UI ID {c.legacy_id or '(hidden on macOS)'}  "
            f"rssi {c.rssi}  {c.name or ''}" for c in cars)
        raise CarNotFound(
            f"{len(cars)} cars are in range; refusing to guess which one to control. "
            f"Pass --address with one of:\n{listing}")
    return cars[0].device


class HyDriveCar:
    """Async context manager wrapping one connection to the car."""

    def __init__(self, device: BLEDevice | str, *, write_uuid: str | None = None,
                 read_uuid: str | None = None, connect_timeout: float = 20.0):
        self._target = device
        self._write_uuid = write_uuid
        self._read_uuid = read_uuid
        self._connect_timeout = connect_timeout
        self._client: BleakClient | None = None
        self._write_char: BleakGATTCharacteristic | None = None
        self._read_char: BleakGATTCharacteristic | None = None
        self._lost = asyncio.Event()

    # -- connection ---------------------------------------------------------
    async def __aenter__(self) -> "HyDriveCar":
        await self.connect()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.disconnect()

    def _on_disconnect(self, _client: BleakClient) -> None:
        log.warning("BLE link to the car was lost")
        self._lost.set()

    @property
    def link_lost(self) -> asyncio.Event:
        return self._lost

    async def connect(self, attempts: int = 3) -> None:
        last: Exception | None = None
        for attempt in range(1, attempts + 1):
            client = BleakClient(self._target, disconnected_callback=self._on_disconnect,
                                 timeout=self._connect_timeout)
            try:
                await client.connect()
                self._client = client
                self._lost.clear()
                self._resolve_characteristics()
                return
            except CharacteristicMissing:
                await client.disconnect()
                raise
            except (BleakError, asyncio.TimeoutError, OSError) as e:
                last = e
                log.info("connect attempt %d/%d failed: %r", attempt, attempts, e)
                try:
                    await client.disconnect()
                except Exception:
                    pass
                await asyncio.sleep(1.0 * attempt)
        raise ConnectFailed(
            f"Could not connect to the car after {attempts} attempts (last error: "
            f"{type(last).__name__}: {last}). Move closer, power-cycle the car, and make sure no "
            f"other program holds the connection. {_platform_hint()}")

    async def disconnect(self) -> None:
        if self._client is not None:
            try:
                await self._client.disconnect()
            except Exception as e:  # already gone is fine
                log.debug("disconnect: %r", e)
            self._client = None

    # -- characteristic resolution -----------------------------------------
    def _resolve_characteristics(self) -> None:
        assert self._client is not None
        chars = [c for s in self._client.services for c in s.characteristics]

        def by_uuid(uuid: str) -> BleakGATTCharacteristic:
            for c in chars:
                if c.uuid.lower() == uuid.lower():
                    return c
            raise CharacteristicMissing(
                f"Characteristic {uuid} not found on the car. Run `discover` to list what the "
                "car actually offers.")

        def by_handle(value_handle: int) -> BleakGATTCharacteristic | None:
            # Backends differ on whether .handle is the declaration or the value
            # handle (value = declaration + 1). Accept both.
            for c in chars:
                if c.handle == value_handle:
                    return c
            for c in chars:
                if c.handle + 1 == value_handle:
                    return c
            return None

        self._write_char = by_uuid(self._write_uuid) if self._write_uuid else by_handle(COMMAND_HANDLE)
        self._read_char = by_uuid(self._read_uuid) if self._read_uuid else by_handle(TELEMETRY_HANDLE)

        missing = [n for n, c in (("command", self._write_char), ("telemetry", self._read_char))
                   if c is None]
        if missing:
            hint = (" macOS does not expose ATT handles, so pass --write-uuid/--read-uuid "
                    "(find them with `discover`)." if sys.platform == "darwin" else "")
            raise CharacteristicMissing(
                f"Could not identify the {' and '.join(missing)} characteristic by ATT handle "
                f"(command 0x{COMMAND_HANDLE:04X}, telemetry 0x{TELEMETRY_HANDLE:04X}).{hint}")
        if "write" not in self._write_char.properties:
            raise CharacteristicMissing(
                f"Command characteristic {self._write_char.uuid} is not writable "
                f"(properties: {self._write_char.properties}); wrong UUID?")
        log.info("command char  : %s (handle %s)", self._write_char.uuid, self._write_char.handle)
        log.info("telemetry char: %s (handle %s)", self._read_char.uuid, self._read_char.handle)

    @property
    def characteristics(self) -> tuple[BleakGATTCharacteristic, BleakGATTCharacteristic]:
        assert self._write_char and self._read_char
        return self._write_char, self._read_char

    # -- I/O ----------------------------------------------------------------
    def _require_link(self) -> BleakClient:
        if self._client is None or self._lost.is_set() or not self._client.is_connected:
            raise LinkLost(
                "Not connected to the car (link lost). The car KEEPS ITS LAST COMMAND when the "
                "link drops - if the motor was running, switch the car off.")
        return self._client

    async def send(self, cmd: Command, timeout: float = 2.0) -> bytes:
        client = self._require_link()
        payload = cmd.encode()
        assert len(payload) == COMMAND_LENGTH
        try:
            # Write *with* response: the original app waited for the ATT
            # write response (BGAPI "procedure completed") as well.
            await asyncio.wait_for(
                client.write_gatt_char(self._write_char, payload, response=True), timeout)
        except asyncio.TimeoutError as e:
            raise WriteFailed(f"Car did not acknowledge command {payload.hex(' ')} "
                              f"within {timeout}s (weak signal?).") from e
        except BleakError as e:
            if self._lost.is_set():
                raise LinkLost(f"Link lost while sending command: {e}") from e
            raise WriteFailed(f"Writing command {payload.hex(' ')} failed: {e}") from e
        return payload

    async def read_raw(self, timeout: float = 2.0) -> bytes:
        client = self._require_link()
        try:
            return bytes(await asyncio.wait_for(client.read_gatt_char(self._read_char), timeout))
        except asyncio.TimeoutError as e:
            raise ReadFailed(f"No telemetry within {timeout}s (weak signal?).") from e
        except BleakError as e:
            if self._lost.is_set():
                raise LinkLost(f"Link lost while reading telemetry: {e}") from e
            raise ReadFailed(f"Reading telemetry failed: {e}") from e

    async def read_telemetry(self, timeout: float = 2.0) -> Telemetry:
        return Telemetry.decode(await self.read_raw(timeout))


async def dump_gatt(device: BLEDevice | str) -> str:
    """Connect and return a human-readable GATT table (for pinning UUIDs)."""
    lines: list[str] = []
    try:
        async with BleakClient(device, timeout=20.0) as client:
            for svc in client.services:
                lines.append(f"service {svc.uuid}  (handle {svc.handle})  {svc.description}")
                for ch in svc.characteristics:
                    mark = ""
                    if ch.handle in (COMMAND_HANDLE, COMMAND_HANDLE - 1):
                        mark = "   <-- likely COMMAND (ATT 0x000F)"
                    elif ch.handle in (TELEMETRY_HANDLE, TELEMETRY_HANDLE - 1):
                        mark = "   <-- likely TELEMETRY (ATT 0x0012)"
                    lines.append(f"  char {ch.uuid}  handle {ch.handle:#06x}  "
                                 f"[{', '.join(ch.properties)}]{mark}")
                    if "read" in ch.properties:
                        try:
                            v = await client.read_gatt_char(ch)
                            lines.append(f"       value ({len(v)} B): {bytes(v).hex(' ')}")
                        except BleakError as e:
                            lines.append(f"       value: <read failed: {e}>")
    except BleakError as e:
        raise ConnectFailed(f"Could not connect to dump the GATT table: {e}. "
                            f"{_platform_hint()}") from e
    return "\n".join(lines)
