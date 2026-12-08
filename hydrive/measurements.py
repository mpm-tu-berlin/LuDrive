"""Physical measurements derived from a telemetry packet.

This is the ONE place that turns protocol fields into the values the UI shows
and the CSV logs. Several mappings are still PROVISIONAL (see PROTOCOL.md):
when hardware validation corrects one, fix it here (and in
protocol.build_telemetry, which the simulator uses) and every consumer follows.
"""

from __future__ import annotations

from .protocol import ERROR_CODES, ChargerState, Telemetry

# Technical data, manual section 9.4.4: 3.3 F, max. 5 V.
SUPERCAP_F = 3.3
SUPERCAP_MAX_V = 5.0
SUPERCAP_MAX_WS = 0.5 * SUPERCAP_F * SUPERCAP_MAX_V ** 2

# Speed constants seen in subvi_interprete-bt-string.vi: 1e6 (us -> s),
# 3 (pulses per wheel revolution?), 0.108576 (wheel circumference in m?).
# The exact formula is PROVISIONAL.
PULSES_PER_REV = 3
WHEEL_CIRCUMFERENCE_M = 0.108576
MAX_PERIOD_US = 2_000_000  # slower than this counts as standing still


def speed_from_period(period_us: int) -> tuple[float, float]:
    """(km/h, wheel rpm) from the pulse period. PROVISIONAL formula."""
    if period_us <= 0 or period_us >= MAX_PERIOD_US:
        return 0.0, 0.0
    rev_per_s = 1e6 / period_us / PULSES_PER_REV
    return rev_per_s * WHEEL_CIRCUMFERENCE_M * 3.6, rev_per_s * 60.0


def period_from_speed(kmh: float) -> int:
    """Inverse of speed_from_period() (simulator)."""
    if kmh <= 0.01:
        return 0
    rev_per_s = kmh / 3.6 / WHEEL_CIRCUMFERENCE_M
    return int(round(1e6 / (rev_per_s * PULSES_PER_REV)))


def measurements(t: Telemetry) -> dict:
    """Flat dict of named, unit-scaled values (JSON- and CSV-friendly)."""
    p = t.provisional
    kmh, rpm = speed_from_period(t.speed_period_raw)
    cells = list(p["fc_cell_v"])
    fc_v = sum(cells)
    sc_v = p["supercap_v"]
    sc_ws = 0.5 * SUPERCAP_F * sc_v * sc_v
    elz_v, elz_a = p["electrolyzer_v"], p["electrolyzer_a"]
    try:
        charger = ChargerState(p["charger_state_raw"]).name.lower()
    except ValueError:
        charger = f"unknown({p['charger_state_raw']})"
    return {
        "index": t.index,
        "battery_warning": p["battery_warning"],
        "supply_connected": p["supply_connected"],
        "testbench_connected": p["testbench_connected"],
        "electrolyzer_connected": p["electrolyzer_connected"],
        "error_code": p["error_code"],
        "error_text": ERROR_CODES.get(p["error_code"], f"Error {p['error_code']}"),
        "sample_ms": t.sample_period_ms,
        "battery_v": t.battery_v,
        "speed_kmh": kmh,
        "motor_rpm": rpm,
        "sc_v": sc_v,
        "sc_a": p["supercap_a"],
        "sc_ws": sc_ws,
        "sc_pct": min(100.0, 100.0 * sc_ws / SUPERCAP_MAX_WS),
        "fc_a": p["fuel_cell_a"],
        "fc_v": fc_v,
        "fc_w": fc_v * p["fuel_cell_a"],
        "cell1_v": cells[0], "cell2_v": cells[1], "cell3_v": cells[2],
        "cell4_v": cells[3], "cell5_v": cells[4],
        "elz_v": elz_v,
        "elz_a": elz_a,
        "elz_w": elz_v * elz_a,
        "tb_a": p["testbench_a"],
        "supply_v": p["supply_v"],
        "charger_state": charger,
    }
