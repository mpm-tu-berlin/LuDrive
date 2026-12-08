"""Data acquisition to CSV, column-compatible with the original software.

Columns and captions follow [str.daq.file] in ini/lang-*.ini, so existing
evaluation spreadsheets keep working. File name as in the manual (5.4.2):
HyDrive-Measurement_YY-MM-DD_hhmmss.csv. English files use "," and a decimal
point, German files ";" and a decimal comma (what Excel expects there).
"""

from __future__ import annotations

import csv
import io
import time
from datetime import datetime
from pathlib import Path

# (measurement or setpoint key, English caption, German caption)
COLUMNS: list[tuple[str, str, str]] = [
    ("timestamp", "Timestamp", "Zeitstempel"),
    ("index", "Index", "Index"),
    ("battery_warning", "Battery voltage warning", "Batterie-Spannungswarnung"),
    ("supply_connected", "Voltage supply connected", "Versorgungsspannung angeschlossen"),
    ("testbench_connected", "Testbench connected", "Prüfstand angeschlossen"),
    ("electrolyzer_connected", "Electrolyzer connected", "Elektrolyseur angeschlossen"),
    ("error_code", "Errorcode", "Fehlercode"),
    ("sample_ms", "Samplerate (ms)", "Sample-Rate (ms)"),
    ("battery_v", "Battery voltage (V)", "Batterie-Spannung (V)"),
    ("speed_kmh", "Vehicle velocity (km/h)", "Fahrzeuggeschwindigkeit (km/h)"),
    ("motor_rpm", "Motor revolutions (RPM)", "Motor-Drehzahl (RPM)"),
    ("sc_v", "Supercap voltage (V)", "Supercap-Spannung (V)"),
    ("sc_a", "Supercap current (A)", "Supercap-Strom (A)"),
    ("sc_ws", "Supercap energy (Ws)", "Supercap-Energie (Ws)"),
    ("fc_a", "Fuel cell stack current (A)", "Brennstoffzellen-Strom (A)"),
    ("fc_v", "Fuel cell stack voltage (V)", "Brennstoffzellen-Stack-Spannung (V)"),
    ("cell1_v", "FC cell voltage 1 (V)", "BZ-Zell-Spannung 1 (V)"),
    ("cell2_v", "FC cell voltage 2 (V)", "BZ-Zell-Spannung 2 (V)"),
    ("cell3_v", "FC cell voltage 3 (V)", "BZ-Zell-Spannung 3 (V)"),
    ("cell4_v", "FC cell voltage 4 (V)", "BZ-Zell-Spannung 4 (V)"),
    ("cell5_v", "FC cell voltage 5 (V)", "BZ-Zell-Spannung 5 (V)"),
    ("elz_v", "Electrolyzer voltage (V)", "Elektrolyseur-Ist-Spannung (V)"),
    ("elz_a", "Electrolyzer current (A)", "Elektrolyseur-Strom (A)"),
    ("tb_a", "Testbench current (A)", "Prüfstand-Strom (A)"),
    ("supply_v", "Supply voltage (V)", "Versorgungsspannung (V)"),
    ("charger_state", "Battery charger-state", "Batterie-Ladezustand"),
    ("set.supercap", "Supercap state", "Supercapzustand"),
    ("set.fuel_cell", "Fuel cell state", "Brennstoffzellenzustand"),
    ("set.fc_sc_series", "FC/SC parallel: f, in series: t", "BZ/SC parallel: f, in Reihe: t"),
    ("set.brake", "Brake state", "Bremszustand"),
    ("set.charge_battery", "Battery charging", "Batterie laden"),
    ("set.recuperation_pct", "Recuperation ratio (%)", "Rekuperationsgrad (%)"),
    ("set.vehicle_power_pct", "Vehicle power (%)", "Fahrzeugleistung (%)"),
    ("set.testbench_power_pct", "Testbench power (%)", "Prüfstandleistung (%)"),
    ("set.reverse", "Reverse gear", "Rückwärtsgang"),
    ("set.eload_a", "Electronic Load (A)", "Elektronische Last (A)"),
    ("set.electrolyzer_v", "Electrolyzer set voltage (V)", "Elektrolyseur-Soll-Spannung (V)"),
    ("set.fan_cm3s", "Fan Flow Rate (cm³/s)", "Lüfterdurchsatz (cm³/s)"),
]


def _fmt(value, decimal_comma: bool) -> str:
    if isinstance(value, bool):
        return "t" if value else "f"
    if isinstance(value, float):
        s = f"{value:.4f}"
        return s.replace(".", ",") if decimal_comma else s
    return "" if value is None else str(value)


def row_values(sample: dict) -> list:
    sp = sample.get("set", {})
    out = []
    for key, _en, _de in COLUMNS:
        if key == "timestamp":
            out.append(datetime.fromtimestamp(sample["t"] / 1000).strftime("%H:%M:%S.%f")[:-3])
        elif key.startswith("set."):
            out.append(sp.get(key[4:], False if key == "set.fc_sc_series" else None))
        else:
            out.append(sample.get(key))
    return out


class Recorder:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self._file: io.TextIOWrapper | None = None
        self._writer = None
        self._decimal_comma = False
        self.path: Path | None = None
        self.started: float | None = None
        self.rows = 0

    @property
    def active(self) -> bool:
        return self._file is not None

    def start(self, lang: str = "en") -> Path:
        if self.active:
            return self.path  # type: ignore[return-value]
        self.directory.mkdir(parents=True, exist_ok=True)
        name = datetime.now().strftime("HyDrive-Measurement_%y-%m-%d_%H%M%S.csv")
        self.path = self.directory / name
        de = lang == "de"
        self._decimal_comma = de
        # utf-8-sig: Excel then shows ³ and umlauts correctly.
        self._file = open(self.path, "w", newline="", encoding="utf-8-sig")
        self._writer = csv.writer(self._file, delimiter=";" if de else ",")
        self._writer.writerow([c[2] if de else c[1] for c in COLUMNS])
        self.started = time.time()
        self.rows = 0
        return self.path

    def write(self, sample: dict) -> None:
        if not self._writer:
            return
        self._writer.writerow([_fmt(v, self._decimal_comma) for v in row_values(sample)])
        self.rows += 1
        if self.rows % 20 == 0:
            self._file.flush()

    def stop(self) -> Path | None:
        path = self.path
        if self._file:
            self._file.close()
        self._file = self._writer = None
        self.started = None
        return path

    def list(self) -> list[dict]:
        if not self.directory.exists():
            return []
        files = sorted(self.directory.glob("HyDrive-Measurement_*.csv"), reverse=True)
        return [{"name": f.name, "bytes": f.stat().st_size,
                 "active": self.active and f == self.path} for f in files]
