import pytest

from hydrive_ui.rules import Rejected, Setpoints, all_off, apply_change, motion_stopped


def change(sp, key, value, **kw):
    return apply_change(sp, key, value, **kw)


def test_clamps_to_manual_limits():
    sp, _ = change(Setpoints(), "vehicle_power_pct", 150)
    assert sp.vehicle_power_pct == 99
    sp, _ = change(sp, "eload_a", 3)
    assert sp.eload_a == 1.0
    sp, _ = change(sp, "electrolyzer_v", 12)
    assert sp.electrolyzer_v == 4.0


def test_rejects_wrong_types_and_unknown_keys():
    with pytest.raises(Rejected):
        change(Setpoints(), "fuel_cell", "yes")
    with pytest.raises(Rejected):
        change(Setpoints(), "eload_a", "lots")
    with pytest.raises(Rejected):
        change(Setpoints(), "fc_sc_series", True)  # not exposed


def test_recuperation_slider_behaves_like_the_original():
    # module_gui.vi: ratio != 0 -> brake, supercap on, fuel cell off, power 0.
    sp = Setpoints(fuel_cell=True, vehicle_power_pct=40)
    sp, _ = change(sp, "recuperation_pct", 50)
    assert (sp.brake, sp.supercap, sp.fuel_cell, sp.vehicle_power_pct) == (True, True, False, 0)
    assert sp.to_command().encode()[2:4] == bytes([0x01 | 0x08, 30])   # 50 % * 0.6
    sp, _ = change(sp, "recuperation_pct", 0)
    assert (sp.brake, sp.supercap) == (False, False)


def test_power_and_recuperation_are_mutually_exclusive():
    # Hardware bug before: power 0 with a ratio still set sent brake + 30 and the
    # motor kept running. In the original, the power slider zeroes recuperation.
    sp, _ = change(Setpoints(), "recuperation_pct", 50)
    sp, _ = change(sp, "vehicle_power_pct", 40)
    assert (sp.recuperation_pct, sp.brake) == (0, False)
    sp, _ = change(sp, "vehicle_power_pct", 0)
    assert sp.to_command().encode()[2:4] == bytes([0x01, 0])


def test_unchanged_recuperation_value_does_not_touch_the_sources():
    sp = Setpoints(fuel_cell=True)
    sp, _ = change(sp, "recuperation_pct", 0)
    assert sp.fuel_cell


def test_reverse_negates_recuperation_too():
    sp, _ = change(Setpoints(reverse=True), "recuperation_pct", 50)
    assert sp.to_command().encode()[3] == 256 - 30


def test_coasting_like_the_original():
    sp, _ = change(Setpoints(fuel_cell=True, vehicle_power_pct=50), "coasting", True)
    assert (sp.recuperation_pct, sp.testbench_power_pct, sp.vehicle_power_pct) == (20, 65, 0)
    assert (sp.brake, sp.supercap, sp.fuel_cell) == (True, True, False)
    sp, _ = change(sp, "coasting", False)
    assert (sp.recuperation_pct, sp.testbench_power_pct, sp.supercap) == (0, 0, False)


def test_touching_a_slider_leaves_coasting():
    sp, _ = change(Setpoints(), "coasting", True)
    sp, _ = change(sp, "testbench_power_pct", 30)
    assert not sp.coasting and sp.recuperation_pct == 20


def test_supercap_off_stops_recuperation():
    sp, _ = change(Setpoints(), "recuperation_pct", 30)
    sp, notes = change(sp, "supercap", False)
    assert sp.recuperation_pct == 0 and not sp.brake and notes


def test_bench_advice_only_warns_like_the_original():
    sp, notes = change(Setpoints(), "electrolyzer_v", 4, bench_connected=False)
    assert sp.electrolyzer_v == 4 and notes
    sp, notes = change(Setpoints(), "reverse", True, bench_connected=True)
    assert sp.reverse and notes


def test_electrolyzer_and_bench_are_exclusive():
    sp, _ = change(Setpoints(), "electrolyzer_v", 4)
    sp, notes = change(sp, "testbench_power_pct", 10)
    assert sp.electrolyzer_v == 0 and notes
    with pytest.raises(Rejected, match="test bench"):
        change(sp, "electrolyzer_v", 4)


def test_reverse_zeroes_power_and_bench_and_sends_negative_drive():
    sp = Setpoints(fuel_cell=True, vehicle_power_pct=40, testbench_power_pct=30)
    sp, notes = change(sp, "reverse", True)
    assert (sp.vehicle_power_pct, sp.testbench_power_pct) == (0, 0) and notes
    sp, _ = change(sp, "vehicle_power_pct", 25)
    assert sp.to_command().encode()[3] == (256 - 25)


def test_safe_states():
    sp = Setpoints(fuel_cell=True, supercap=True, vehicle_power_pct=50, electrolyzer_v=0,
                   testbench_power_pct=20, eload_a=0.5, fan_cm3s=400, sample_period_s=0.5)
    m = motion_stopped(sp)
    assert (m.vehicle_power_pct, m.testbench_power_pct, m.electrolyzer_v) == (0, 0, 0)
    assert m.fuel_cell and m.eload_a == 0.5          # sources/load untouched
    off = all_off(sp)
    assert off.to_command().encode()[2:9] == bytes(7) and off.sample_period_s == 0.5
