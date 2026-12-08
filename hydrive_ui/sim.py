"""A simulated car with the same interface as hydrive.ble.HyDriveCar.

Physics are deliberately simple but show the right tendencies (fuel-cell
polarisation and fan dependence, supercap charging, recuperation, electrolyzer
U/I curve) so the UI can be developed, demonstrated and tested without
hardware. Commands and telemetry go through the real encoder/decoder.
"""

from __future__ import annotations

import asyncio
import math
import random
import time

from hydrive.measurements import SUPERCAP_F, period_from_speed
from hydrive.protocol import Command, Telemetry, build_telemetry

SIM_ADDRESS = "SIM-00:07:80:00:00:00"


class SimCar:
    def __init__(self, *, on_bench: bool = True) -> None:
        self.link_lost = asyncio.Event()
        self.on_bench = on_bench
        self.cmd = Command()
        self._index = 0
        self._last = time.monotonic()
        self.speed_kmh = 0.0
        self.sc_v = 0.4
        self.battery_v = 3.95
        self.fc_a = 0.0
        self.sc_a = 0.0
        self.tb_a = 0.0
        self.cells = [0.0] * 5
        self.elz_v = 0.0
        self.elz_a = 0.0
        self.h2_ml = 60.0  # car tanks: 2 x 30 cm3

    async def connect(self) -> None:
        await asyncio.sleep(0.3)
        self.link_lost.clear()

    async def disconnect(self) -> None:
        pass

    async def send(self, cmd: Command) -> bytes:
        payload = cmd.encode()
        self.cmd = Command.decode(payload)  # exactly what the car would see
        return payload

    async def read_telemetry(self) -> Telemetry:
        await asyncio.sleep(0.01)
        self._step()
        self._index += 1
        noise = lambda s: random.gauss(0.0, s)  # noqa: E731
        raw = build_telemetry(
            index=self._index, revs=(2, 3, 5, 2),
            battery_warning=self.battery_v < 3.15, supply_connected=self.on_bench,
            testbench_connected=self.on_bench, electrolyzer_connected=self.on_bench,
            sample_period_ms=self.cmd.sample_period_100ms * 100,
            battery_v=self.battery_v + noise(0.003),
            speed_period_raw=period_from_speed(self.speed_kmh),
            supercap_v=self.sc_v + noise(0.005), supercap_a=-self.sc_a + noise(0.01),  # car: charging > 0
            fuel_cell_a=max(0.0, self.fc_a + noise(0.003)),
            fc_cell_v=tuple(max(0.0, c + noise(0.003)) for c in self.cells),
            electrolyzer_v=max(0.0, self.elz_v + noise(0.003)),
            electrolyzer_a=max(0.0, self.elz_a + noise(0.005)),
            testbench_a=max(0.0, self.tb_a + noise(0.005)),
            supply_v=(5.0 + noise(0.01)) if self.on_bench else 0.0,
            charger_state=4 if self.cmd.charge_battery else 0,
        )
        return Telemetry.decode(raw)

    # -- physics -------------------------------------------------------------
    def _step(self) -> None:
        now = time.monotonic()
        dt = min(1.0, now - self._last)
        self._last = now
        c = self.cmd
        drive = 0 if c.brake else c.vehicle_power_pct           # signed, -99..99
        recup = c.recuperation_pct if c.brake else 0.0
        bench = c.testbench_power_pct if self.on_bench else 0.0

        # Fuel cell: per-cell polarisation, internal resistance falls with fan flow.
        fan = min(1.0, c.fan_flow_cm3s / 616.0)
        h2_ok = self.h2_ml > 0.5
        r_cell = 0.45 - 0.25 * fan
        fc_max_a = 0.2 + 0.25 * fan

        motor_a = 0.04 + 0.26 * abs(drive) / 99.0 if drive else 0.0
        load_a = c.eload_a + motor_a
        fc_avail = c.fuel_cell and h2_ok
        charge_sc = 0.0
        if fc_avail:
            v_stack_open = 5 * 0.95
            if c.supercap and self.sc_v < v_stack_open - 0.5:
                charge_sc = min(0.4, (v_stack_open - 0.5 - self.sc_v) * 0.3)
            self.fc_a = min(fc_max_a, load_a + charge_sc)
            from_fc_to_load = min(self.fc_a, load_a)
        else:
            self.fc_a = 0.0
            from_fc_to_load = 0.0
        self.cells = [
            (0.96 - 0.06 * math.log1p(self.fc_a / 0.005) - r_cell * self.fc_a) * (1 + 0.01 * k)
            if fc_avail else 0.0 for k in range(5)]
        self.h2_ml = max(0.0, self.h2_ml - self.fc_a * dt * 0.15)

        # Supercap supplies the rest of the load, receives FC charge and recuperation.
        sc_supply = 0.0
        if c.supercap and self.sc_v > 0.3:
            sc_supply = max(0.0, load_a - from_fc_to_load)
        recup_a = 0.006 * recup * self.speed_kmh if (c.supercap and recup) else 0.0
        self.sc_a = sc_supply - (self.fc_a - from_fc_to_load if c.supercap else 0.0) - recup_a
        self.sc_v = min(5.0, max(0.0, self.sc_v - self.sc_a * dt / SUPERCAP_F))

        # Vehicle speed: motor and bench push, recuperation and friction brake.
        powered = abs(drive) > 0 and (fc_avail or (c.supercap and self.sc_v > 0.3))
        target = (8.0 * abs(drive) / 99.0 if powered else 0.0) + 7.0 * bench / 100.0
        tau = 1.5 if target > self.speed_kmh else 3.0 / (1 + recup / 25.0)
        self.speed_kmh += (target - self.speed_kmh) * min(1.0, dt / tau)
        self.tb_a = 0.15 + 1.5 * bench / 100.0 + 0.004 * recup if bench else 0.0

        # Electrolyzer (needs bench supply): decomposition starts at ~1.5 V.
        if self.on_bench and c.electrolyzer_v > 0 and not bench:
            self.elz_v += (c.electrolyzer_v - self.elz_v) * min(1.0, dt / 0.8)
            self.elz_a = min(2.5, max(0.0, (self.elz_v - 1.48) / 0.85))
            self.h2_ml = min(60.0, self.h2_ml + self.elz_a * dt * 0.07)
        else:
            self.elz_v *= max(0.0, 1 - dt / 0.8)
            self.elz_a = 0.0

        # System battery: slow drain, charging on the bench.
        if c.charge_battery and self.on_bench:
            self.battery_v = min(4.2, self.battery_v + 0.004 * dt)
        else:
            self.battery_v = max(3.0, self.battery_v - 0.00005 * dt)
