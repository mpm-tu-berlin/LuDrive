"""Operator setpoints and the rules of the original HyDrive Control Suite.

The backend is the authority: the browser greys out controls for comfort, but
every change goes through apply_change() here. Pure functions, unit-tested.

Behaviour of the original GUI (recovered from module_gui.vi's compiled code,
see PROTOCOL.md "Original GUI rules"):
* Vehicle power and recuperation are mutually exclusive: moving one slider
  sets the other to 0. The brake flag is simply "recuperation ratio != 0".
* Setting a recuperation ratio switches the supercap on and the fuel cell off;
  setting it back to 0 switches the supercap off.
* Reverse negates both vehicle power and recuperation on the wire. Toggling it
  zeroes vehicle power and test-bench power.
* Coasting on: recuperation 20 %, bench 65 %, vehicle power 0, supercap on,
  fuel cell off. Coasting off: recuperation 0, bench 0, supercap off.
* Electrolyzer button sets 4 V; auto-off after config.ini electro.timeout
  (180 s), enforced by the controller timer.

Additions from the manual, not found in the original's code:
* Electrolyzer and test-bench motor are mutually exclusive (p40, p55, p73).
* Recuperation must not exceed 4 min (p58): enforced by the controller timer.
* Bench-dependent advice (reverse only off the bench, electrolyzer, e-load and
  recuperation only on it, p18/p59) is shown as a warning, never blocked:
  the original does not block on the bench flag either.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields, replace

from hydrive.protocol import Command

# key -> (min, max) for numeric setpoints, in UI units.
LIMITS: dict[str, tuple[float, float]] = {
    "vehicle_power_pct": (0.0, 99.0),       # manual 9.4: motor 0..99 %
    "recuperation_pct": (0.0, 100.0),
    "testbench_power_pct": (0.0, 100.0),
    "eload_a": (0.0, 1.0),                   # manual 9.5: max. 1 A
    "electrolyzer_v": (0.0, 4.0),            # manual 9.6: max. 4 V
    "fan_cm3s": (0.0, 616.0),                # UI scale of the original
    "sample_period_s": (0.1, 5.0),           # manual 9.4.1: 0.1 .. 5 s
}
ELECTROLYZER_BUTTON_V = 4.0
COASTING_RECUP_PCT = 20.0
COASTING_BENCH_PCT = 65.0
RECUP_LIMIT_S = 240.0
ELECTROLYZER_TIMEOUT_S = 180.0


class Rejected(Exception):
    """Change refused; str(e) is shown to the operator."""


@dataclass(frozen=True)
class Setpoints:
    fuel_cell: bool = False
    supercap: bool = False
    charge_battery: bool = False
    coasting: bool = False
    reverse: bool = False
    vehicle_power_pct: float = 0.0
    recuperation_pct: float = 0.0
    testbench_power_pct: float = 0.0
    eload_a: float = 0.0
    electrolyzer_v: float = 0.0
    fan_cm3s: float = 0.0
    sample_period_s: float = 0.2

    @property
    def brake(self) -> bool:
        """As in the original: brake flag = recuperation ratio != 0. The rules
        keep vehicle power at 0 whenever a ratio is set."""
        return self.recuperation_pct > 0

    @property
    def electrolyzer_on(self) -> bool:
        return self.electrolyzer_v > 0

    def to_command(self) -> Command:
        # Reverse gear has no flag bit: the original negates vehicle power and
        # recuperation (confirmed in module_gui.vi; reverse confirmed on hardware).
        sign = -1.0 if self.reverse else 1.0
        return Command(
            supercap=self.supercap,
            fuel_cell=self.fuel_cell,
            fc_sc_series=False,
            brake=self.brake,
            charge_battery=self.charge_battery,
            vehicle_power_pct=sign * self.vehicle_power_pct,
            recuperation_pct=sign * self.recuperation_pct,
            testbench_power_pct=self.testbench_power_pct,
            eload_a=self.eload_a,
            electrolyzer_v=self.electrolyzer_v,
            sample_period_100ms=max(1, round(self.sample_period_s * 10)),
            fan_flow_cm3s=self.fan_cm3s,
        )

    def as_dict(self) -> dict:
        d = asdict(self)
        d["brake"] = self.brake
        return d


BOOL_KEYS = {f.name for f in fields(Setpoints) if f.type in ("bool", bool)}
SETTABLE = BOOL_KEYS | set(LIMITS)


def _coerce(key: str, value) -> bool | float:
    if key in BOOL_KEYS:
        if not isinstance(value, bool):
            raise Rejected(f"{key} must be true or false")
        return value
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise Rejected(f"{key} must be a number") from None
    if v != v:
        raise Rejected(f"{key} must be a number")
    lo, hi = LIMITS[key]
    return min(hi, max(lo, v))


def apply_change(sp: Setpoints, key: str, value, *,
                 bench_connected: bool | None = None) -> tuple[Setpoints, list[str]]:
    """Return (new setpoints, notices) or raise Rejected."""
    if key not in SETTABLE:
        raise Rejected(f"Unknown setting {key!r}")
    v = _coerce(key, value)
    notes: list[str] = []
    new = sp

    if key == "supercap" and not v and (sp.recuperation_pct > 0 or sp.coasting):
        new = replace(new, recuperation_pct=0.0, coasting=False,
                      testbench_power_pct=0.0 if sp.coasting else new.testbench_power_pct)
        notes.append("Recuperation stopped: it needs the supercap.")

    elif key == "vehicle_power_pct":
        # Original: the power slider zeroes recuperation (and so the brake flag).
        new = replace(new, recuperation_pct=0.0)

    elif key == "recuperation_pct" and v != sp.recuperation_pct:
        # Original: the recuperation slider zeroes vehicle power, switches the
        # fuel cell off and the supercap on (off again at 0 %).
        new = replace(new, vehicle_power_pct=0.0, fuel_cell=False, supercap=v > 0)
        if v > 0 and bench_connected is False:
            notes.append("Recuperation needs the test bench to turn the wheels, but the car "
                         "reports it is not on the bench.")

    elif key == "coasting":
        if v and not sp.coasting:
            if sp.electrolyzer_on:
                notes.append("Electrolyzer switched off: it cannot run while the test bench "
                             "motor runs.")
            new = replace(new, recuperation_pct=COASTING_RECUP_PCT,
                          testbench_power_pct=COASTING_BENCH_PCT, vehicle_power_pct=0.0,
                          supercap=True, fuel_cell=False, electrolyzer_v=0.0)
            if bench_connected is False:
                notes.append("Coasting needs the test bench, but the car reports it is not "
                             "on the bench.")
        elif not v and sp.coasting:
            new = replace(new, recuperation_pct=0.0, testbench_power_pct=0.0, supercap=False)

    elif key == "testbench_power_pct" and v > 0 and sp.electrolyzer_on:
        new = replace(new, electrolyzer_v=0.0)
        notes.append("Electrolyzer switched off: it cannot run while the test bench motor runs.")

    elif key == "electrolyzer_v" and v > 0:
        if sp.testbench_power_pct > 0 or sp.coasting:
            raise Rejected("The electrolyzer cannot run while the test bench motor runs. "
                           "Set test bench power to 0 first.")
        if bench_connected is False:
            notes.append("The electrolyzer is supplied by the test bench, but the car reports "
                         "it is not on the bench.")

    elif key == "reverse" and v != sp.reverse:
        # Original: the gear change zeroes vehicle power and test-bench power.
        if sp.vehicle_power_pct > 0 or sp.testbench_power_pct > 0:
            notes.append("Vehicle and test bench power set to 0 for the gear change.")
        new = replace(new, vehicle_power_pct=0.0, testbench_power_pct=0.0, coasting=False)
        if v and bench_connected:
            notes.append("Reverse gear is meant for driving off the test bench (manual 5.3.4).")

    elif key == "eload_a" and v > 0 and bench_connected is False:
        notes.append("The electronic load is on the test bench, but the car reports it is not "
                     "on the bench.")

    new = replace(new, **{key: v})

    # Touching any coasting-controlled slider leaves coasting mode.
    if new.coasting and key in ("recuperation_pct", "testbench_power_pct", "vehicle_power_pct"):
        new = replace(new, coasting=False)
    return new, notes


def motion_stopped(sp: Setpoints) -> Setpoints:
    """Safe state when the operator is gone: nothing moves, no H2 production.
    Energy sources, fan and load stay as they were."""
    return replace(sp, vehicle_power_pct=0.0, recuperation_pct=0.0, testbench_power_pct=0.0,
                   coasting=False, reverse=False, electrolyzer_v=0.0)


def all_off(sp: Setpoints) -> Setpoints:
    """Emergency stop: everything off (the original app's default command)."""
    return Setpoints(sample_period_s=sp.sample_period_s)
