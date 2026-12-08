"""HyDrive / "Etude B car" BLE application protocol.

Reverse-engineered from the LabVIEW 2015 build of *HyDrive Control Suite*
(see PROTOCOL.md for how each fact was established and how sure we are).

Two GATT characteristics carry everything:

* COMMAND   - written by the PC, ATT value handle 0x000F, 11-byte packet
* TELEMETRY - read (polled) by the PC, ATT value handle 0x0012, ~47 bytes

All multi-byte integers are little-endian.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from enum import IntEnum, IntFlag

# ATT value handles used by the original software (BLED112 / BGAPI).
COMMAND_HANDLE = 0x000F
TELEMETRY_HANDLE = 0x0012

COMMAND_HEADER = b"\x01\x00"
COMMAND_LENGTH = 11

# The original app's built-in "all off" command, copied verbatim from the
# data space of module_bt-com.vi. Used as a golden value in the tests.
DEFAULT_COMMAND_BYTES = bytes.fromhex("0100000000000000000100")


class CommandFlags(IntFlag):
    """Byte 2 of the command packet (LabVIEW 'Boolean Array To Number')."""

    SUPERCAP = 0x01         # bool.sc       - "Supercap" on/off
    FUEL_CELL = 0x02        # bool.fc       - "Fuel Cell" on/off
    FC_SC_SERIES = 0x04     # bool.fc.sc.mode - FC/SC parallel: 0, in series: 1
    BRAKE = 0x08            # bool.brake    - drive byte carries recuperation
    CHARGE_BATTERY = 0x10   # bool.bat      - "Charge System Battery"


def _clamp_i8(value: float) -> int:
    """LabVIEW 'To I8' semantics: round to nearest, saturate at -128/127."""
    if value != value:  # NaN
        return 0
    return max(-128, min(127, int(round(value))))


def _clamp_u8(value: float) -> int:
    if value != value:
        return 0
    return max(0, min(255, int(round(value))))


def _clamp_u16(value: float) -> int:
    if value != value:
        return 0
    return max(0, min(0xFFFF, int(round(value))))


@dataclass
class Command:
    """Complete desired state of the car. Every write sends ALL fields.

    Units follow the original GUI. Scaling to wire units is done in encode().
    """

    supercap: bool = False
    fuel_cell: bool = False
    fc_sc_series: bool = False
    brake: bool = False
    charge_battery: bool = False
    vehicle_power_pct: float = 0.0     # "Vehicle Power (%)" slider; signed
    recuperation_pct: float = 0.0      # "Recuperation Ratio (%)"; used when brake
    testbench_power_pct: float = 0.0   # "Test Bench Power (%)"
    eload_a: float = 0.0               # "Electronic Load Set Value (A)"
    electrolyzer_v: float = 0.0        # "Electrolyzer Voltage Set Value (V)"
    sample_period_100ms: int = 1       # telemetry sample period, 100 ms units
    fan_flow_cm3s: float = 0.0         # "Fan Flow Rate (cm³/s)"

    @property
    def flags(self) -> CommandFlags:
        f = CommandFlags(0)
        if self.supercap:
            f |= CommandFlags.SUPERCAP
        if self.fuel_cell:
            f |= CommandFlags.FUEL_CELL
        if self.fc_sc_series:
            f |= CommandFlags.FC_SC_SERIES
        if self.brake:
            f |= CommandFlags.BRAKE
        if self.charge_battery:
            f |= CommandFlags.CHARGE_BATTERY
        return f

    def encode(self) -> bytes:
        # Byte 3: while braking the drive byte carries recuperation * 0.6,
        # otherwise the raw vehicle power percentage.
        drive = self.recuperation_pct * 0.6 if self.brake else self.vehicle_power_pct
        # Electrolyzer set voltage: 'In Range and Coerce' to 0..4 V, then mV.
        elz_v = min(4.0, max(0.0, self.electrolyzer_v))
        # Fan: subvi_fan-flow-rate-to-rel-vel.vi multiplies by 0.16233766 (=1/6.16).
        fan_pct = self.fan_flow_cm3s * 0.1623376623
        return COMMAND_HEADER + struct.pack(
            "<BbbHHBB",
            int(self.flags),
            _clamp_i8(drive),
            _clamp_i8(self.testbench_power_pct * 0.5),
            _clamp_u16(self.eload_a * 1000.0),
            _clamp_u16(elz_v * 1000.0),
            # The app converts its U16 sample period to U8 by truncation.
            int(self.sample_period_100ms) & 0xFF,
            _clamp_u8(fan_pct),
        )

    @classmethod
    def decode(cls, data: bytes) -> "Command":
        """Inverse of encode() (lossy where encode() scales/clamps)."""
        if len(data) != COMMAND_LENGTH or data[:2] != COMMAND_HEADER:
            raise ValueError(f"not a command packet: {data.hex(' ')}")
        flags, drive, tb, eload, elz, sample, fan = struct.unpack("<BbbHHBB", data[2:])
        f = CommandFlags(flags)
        brake = bool(f & CommandFlags.BRAKE)
        return cls(
            supercap=bool(f & CommandFlags.SUPERCAP),
            fuel_cell=bool(f & CommandFlags.FUEL_CELL),
            fc_sc_series=bool(f & CommandFlags.FC_SC_SERIES),
            brake=brake,
            charge_battery=bool(f & CommandFlags.CHARGE_BATTERY),
            vehicle_power_pct=0.0 if brake else float(drive),
            recuperation_pct=drive / 0.6 if brake else 0.0,
            testbench_power_pct=tb / 0.5,
            eload_a=eload / 1000.0,
            electrolyzer_v=elz / 1000.0,
            sample_period_100ms=sample,
            fan_flow_cm3s=fan / 0.1623376623,
        )


# enum16 labels found in subvi_interprete-bt-string.vi (order confirmed,
# numeric values assumed to be 0..3).
ERROR_CODES = {
    0: "No error",
    1: "Electrolyzer short circuit",
    2: "Car motor overload",
    3: "Test bench motor overload",
}


class ChargerState(IntEnum):
    """enum.charge.state from charger-state.ctl."""

    IDLE = 0
    WAIT = 1
    CAPTURE_VOLTAGE = 2
    CHECK_VOLTAGE = 3
    CHARGING = 4
    CHARGED = 5


# Telemetry layout. CONFIRMED = traced through the parser's machine code to
# the output field. PROVISIONAL = offset/length/scale seen in the parser's
# constants, field assignment inferred from ordering. Verify on hardware.
TELEMETRY_MIN_LENGTH = 47


@dataclass
class Telemetry:
    raw: bytes
    index: int                       # CONFIRMED  bytes 0-1  packet counter
    rev_protocol: int                # CONFIRMED  byte 2
    rev_fw_ble: int                  # CONFIRMED  byte 3
    rev_fw_energy_mgmt: int          # CONFIRMED  byte 4
    rev_fw_teststand: int            # CONFIRMED  byte 5
    sample_period_ms: int            # CONFIRMED  byte 13 x 100
    battery_v: float                 # CONFIRMED  bytes 14-15 i16 mV
    speed_period_raw: int            # CONFIRMED  bytes 16-19 i32 (pulse period)
    provisional: dict[str, float | int] = field(default_factory=dict)

    @classmethod
    def decode(cls, data: bytes) -> "Telemetry":
        if len(data) < TELEMETRY_MIN_LENGTH:
            raise ValueError(
                f"telemetry too short: got {len(data)} bytes, need {TELEMETRY_MIN_LENGTH}: "
                f"{data.hex(' ')}"
            )

        def i16(off: int) -> int:
            return struct.unpack_from("<h", data, off)[0]

        prov: dict[str, float | int] = {
            "status_bytes_6_12": data[6:13].hex(" "),
            # Bit/byte assignment guessed from the order of the CSV columns
            # (warning, supply, bench, electrolyzer, error code). Unverified.
            "battery_warning": bool(data[6] & 0x01),
            "supply_connected": bool(data[6] & 0x02),
            "testbench_connected": bool(data[6] & 0x04),
            "electrolyzer_connected": bool(data[6] & 0x08),
            "error_code": struct.unpack_from("<H", data, 7)[0],
            # mV like the other voltages (hardware: x10 read 31.5 V for 3.15 V).
            "supercap_v": i16(20) / 1000.0,
            # Hardware: the old Hall-sensor formula (raw/1000 - 3.3/2) * 10 read a
            # constant -16.44 A at rest, i.e. raw = 6. The firmware already sends
            # an offset-free signed value; mA is the working assumption.
            "supercap_a": -i16(22) / 1000.0,    # delivering > 0, like the fuel cell
            "supercap_a_raw": i16(22),
            # Sign confirmed on hardware: the raw value is negative while the
            # stack delivers current, so it is flipped to read positive.
            "fuel_cell_a": -i16(24) / 1000.0,
            "fc_cell_v": [i16(o) / 1000.0 for o in (26, 28, 30, 32, 34)],
            "electrolyzer_v": i16(36) / 1000.0,
            "electrolyzer_a": i16(38) / 1000.0,
            "bytes_40_41": data[40:42].hex(" "),
            "testbench_a": i16(42) / 1000.0,
            "supply_v": i16(44) / 1000.0,
            "charger_state_raw": data[46],
        }
        return cls(
            raw=bytes(data),
            index=struct.unpack_from("<H", data, 0)[0],
            rev_protocol=data[2],
            rev_fw_ble=data[3],
            rev_fw_energy_mgmt=data[4],
            rev_fw_teststand=data[5],
            sample_period_ms=data[13] * 100,
            battery_v=i16(14) / 1000.0,
            speed_period_raw=struct.unpack_from("<i", data, 16)[0],
            provisional=prov,
        )

    def summary(self) -> str:
        return (
            f"#{self.index:5d}  battery {self.battery_v:6.3f} V  "
            f"period {self.speed_period_raw:8d}  "
            f"fw p{self.rev_protocol}/ble{self.rev_fw_ble}/em{self.rev_fw_energy_mgmt}/"
            f"tb{self.rev_fw_teststand}"
        )


def build_telemetry(*, index: int = 0, revs: tuple[int, int, int, int] = (1, 1, 1, 1),
                    battery_warning: bool = False, supply_connected: bool = False,
                    testbench_connected: bool = False, electrolyzer_connected: bool = False,
                    error_code: int = 0, sample_period_ms: int = 100, battery_v: float = 0.0,
                    speed_period_raw: int = 0, supercap_v: float = 0.0, supercap_a: float = 0.0,
                    fuel_cell_a: float = 0.0, fc_cell_v: tuple[float, ...] = (0.0,) * 5,
                    electrolyzer_v: float = 0.0, electrolyzer_a: float = 0.0,
                    testbench_a: float = 0.0, supply_v: float = 0.0,
                    charger_state: int = 0) -> bytes:
    """Inverse of Telemetry.decode() for the simulator and tests.

    Follows the same (partly PROVISIONAL) layout, so when a field moves after
    hardware validation, decode() and this function change together.
    """
    def i16(v: float) -> bytes:
        return struct.pack("<h", max(-32768, min(32767, int(round(v)))))

    out = bytearray(TELEMETRY_MIN_LENGTH)
    out[0:2] = struct.pack("<H", index & 0xFFFF)
    out[2:6] = bytes(revs)
    out[6] = (battery_warning * 0x01 | supply_connected * 0x02 | testbench_connected * 0x04
              | electrolyzer_connected * 0x08)
    out[7:9] = struct.pack("<H", error_code)
    out[13] = max(0, min(255, sample_period_ms // 100))
    out[14:16] = i16(battery_v * 1000)
    out[16:20] = struct.pack("<i", speed_period_raw)
    out[20:22] = i16(supercap_v * 1000)
    out[22:24] = i16(-supercap_a * 1000)
    out[24:26] = i16(-fuel_cell_a * 1000)
    for k, v in enumerate(fc_cell_v[:5]):
        out[26 + 2 * k:28 + 2 * k] = i16(v * 1000)
    out[36:38] = i16(electrolyzer_v * 1000)
    out[38:40] = i16(electrolyzer_a * 1000)
    out[42:44] = i16(testbench_a * 1000)
    out[44:46] = i16(supply_v * 1000)
    out[46] = charger_state
    return bytes(out)
