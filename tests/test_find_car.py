"""find_car() selection logic, with the BLE scanner mocked out."""
import asyncio
from types import SimpleNamespace

import pytest

import hydrive.ble as ble


def _car(address, name="EtudeCar", rssi=-50):
    return ble.FoundCar(SimpleNamespace(address=address, name=name), rssi, name, {})


def _run(monkeypatch, found):
    async def fake_scan(timeout=8.0):
        return found
    monkeypatch.setattr(ble, "scan", fake_scan)
    return asyncio.run(ble.find_car(None, timeout=0.1))


def test_single_car_is_selected(monkeypatch):
    dev = _run(monkeypatch, [_car("00:07:80:7F:03:73"), _car("AA:BB:CC:DD:EE:FF", name="Phone")])
    assert dev.address == "00:07:80:7F:03:73"


def test_two_cars_refuse_and_list_old_ui_ids(monkeypatch):
    with pytest.raises(ble.CarNotFound, match="2 cars are in range") as e:
        _run(monkeypatch, [_car("00:07:80:7F:03:73"), _car("00:07:80:05:EA:42", rssi=-70)])
    assert "73037F800700" in str(e.value) and "42EA05800700" in str(e.value)


def test_bluegiga_mac_without_name_counts_as_car(monkeypatch):
    dev = _run(monkeypatch, [_car("00:07:80:11:22:33", name=None)])
    assert dev.address == "00:07:80:11:22:33"


def test_no_car(monkeypatch):
    with pytest.raises(ble.CarNotFound, match="EtudeCar"):
        _run(monkeypatch, [_car("AA:BB:CC:DD:EE:FF", name="Phone")])
