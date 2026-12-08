import struct

import pytest

from hydrive.protocol import (DEFAULT_COMMAND_BYTES, Command, CommandFlags, Telemetry)


def test_default_matches_original_app_constant():
    # 01 00 00 00 00 00 00 00 00 01 00 is stored verbatim in module_bt-com.vi
    assert Command().encode() == DEFAULT_COMMAND_BYTES
    assert len(DEFAULT_COMMAND_BYTES) == 11


def test_flag_bits():
    c = Command(supercap=True, fuel_cell=True, fc_sc_series=True, brake=True, charge_battery=True)
    assert c.encode()[2] == 0x1F
    assert Command(fuel_cell=True).encode()[2] == CommandFlags.FUEL_CELL == 0x02


def test_vehicle_power_signed_and_saturated():
    assert Command(vehicle_power_pct=30).encode()[3] == 30
    assert struct.unpack("b", Command(vehicle_power_pct=-30).encode()[3:4])[0] == -30
    assert Command(vehicle_power_pct=500).encode()[3] == 127


def test_brake_sends_recuperation_instead_of_power():
    c = Command(brake=True, vehicle_power_pct=80, recuperation_pct=50)
    assert c.encode()[3] == 30  # 50 * 0.6


def test_scaled_fields_little_endian():
    c = Command(testbench_power_pct=65, eload_a=0.5, electrolyzer_v=9.0,
                sample_period_100ms=10, fan_flow_cm3s=616)
    b = c.encode()
    assert b[4] == round(65 * 0.5)
    assert b[5:7] == (500).to_bytes(2, "little")
    assert b[7:9] == (4000).to_bytes(2, "little")  # clamped to 4 V
    assert b[9] == 10
    assert b[10] == 100  # 616 cm³/s -> 100 %


def test_roundtrip():
    c = Command(fuel_cell=True, vehicle_power_pct=42, eload_a=0.25, electrolyzer_v=1.8)
    d = Command.decode(c.encode())
    assert d.fuel_cell and d.vehicle_power_pct == 42
    assert d.eload_a == pytest.approx(0.25) and d.electrolyzer_v == pytest.approx(1.8)


def test_decode_rejects_garbage():
    with pytest.raises(ValueError):
        Command.decode(b"\x02\x00" + bytes(9))


def test_telemetry_confirmed_fields():
    raw = bytearray(47)
    raw[0:2] = (513).to_bytes(2, "little")
    raw[2:6] = bytes([1, 2, 3, 4])
    raw[13] = 1
    raw[14:16] = (3912).to_bytes(2, "little", signed=True)
    raw[16:20] = (12345).to_bytes(4, "little", signed=True)
    t = Telemetry.decode(bytes(raw))
    assert t.index == 513
    assert (t.rev_protocol, t.rev_fw_ble, t.rev_fw_energy_mgmt, t.rev_fw_teststand) == (1, 2, 3, 4)
    assert t.sample_period_ms == 100
    assert t.battery_v == pytest.approx(3.912)
    assert t.speed_period_raw == 12345


def test_source_currents_are_positive_when_delivering():
    # On the wire both currents are negative while the source delivers.
    raw = bytearray(47)
    raw[22:24] = (-1500).to_bytes(2, "little", signed=True)   # supercap discharging
    raw[24:26] = (-800).to_bytes(2, "little", signed=True)    # fuel cell delivering
    p = Telemetry.decode(bytes(raw)).provisional
    assert p["supercap_a"] == pytest.approx(1.5)
    assert p["fuel_cell_a"] == pytest.approx(0.8)


def test_telemetry_too_short_has_clear_message():
    with pytest.raises(ValueError, match="too short"):
        Telemetry.decode(b"\x00" * 10)


# -- address notations -------------------------------------------------------
from hydrive.address import (is_bluegiga, legacy_from_mac, mac_from_legacy,  # noqa: E402
                             normalize_user_address)


def test_old_ui_id_is_reversed_mac():
    # Example from the manual (p46/p66) and the default baked into the old app
    assert mac_from_legacy("73037F800700") == "00:07:80:7F:03:73"
    assert mac_from_legacy("42ea05800700") == "00:07:80:05:EA:42"
    assert legacy_from_mac("00:07:80:7f:03:73") == "73037F800700"
    assert is_bluegiga(mac_from_legacy("73037F800700"))


def test_short_old_ui_id_rejected_with_explanation():
    with pytest.raises(ValueError, match="12 hex digits"):
        mac_from_legacy("AB7F800700")


def test_normalize_user_address():
    assert normalize_user_address("73037F800700") == "00:07:80:7F:03:73"
    assert normalize_user_address("00-07-80-7f-03-73") == "00:07:80:7F:03:73"
    u = "1f2e3d4c-5b6a-7980-1a2b-3c4d5e6f7a8b"
    assert normalize_user_address(u) == u.upper()
    with pytest.raises(ValueError):
        normalize_user_address("AB7F800700")
