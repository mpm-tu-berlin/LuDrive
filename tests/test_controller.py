"""Controller behaviour against the simulated car (no Bluetooth needed)."""

import asyncio
import csv

from hydrive.protocol import Command
from hydrive_ui.controller import Controller
from hydrive_ui.sim import SimCar


class RecordingCar(SimCar):
    def __init__(self):
        super().__init__()
        self.sent: list[Command] = []

    async def send(self, cmd):
        self.sent.append(cmd)
        return await super().send(cmd)


def make(tmp_path, **kw):
    cars = []

    async def open_link(_addr):
        cars.append(RecordingCar())
        return cars[-1]

    async def scan():
        return []

    ctl = Controller(open_link=open_link, scan=scan, data_dir=tmp_path, **kw)
    return ctl, cars


async def client(ctl):
    inbox = []

    async def send(msg):
        inbox.append(msg)

    return ctl.add_client(send), inbox


async def connected(ctl):
    await ctl.start()
    c, inbox = await client(ctl)
    await ctl.handle(c, {"type": "connect"})
    for _ in range(100):
        if ctl.link_status == "connected":
            break
        await asyncio.sleep(0.02)
    assert ctl.link_status == "connected"
    return c, inbox


def run(coro):
    return asyncio.run(coro)


def test_setpoints_reach_the_car_and_samples_flow(tmp_path):
    async def go():
        ctl, cars = make(tmp_path)
        c, inbox = await connected(ctl)
        assert await ctl.handle(c, {"type": "set", "key": "fuel_cell", "value": True}) is None
        await ctl.handle(c, {"type": "set", "key": "vehicle_power_pct", "value": 40})
        await asyncio.sleep(0.6)
        assert cars[0].sent[-1].fuel_cell and cars[0].sent[-1].vehicle_power_pct == 40
        assert any(m["type"] == "sample" for m in inbox)
        await ctl.shutdown()
        # leaving sends the all-off command
        assert cars[0].sent[-1].encode() == Command().encode()[:9] + bytes([2, 0])
    run(go())


def test_viewer_cannot_drive_but_can_stop(tmp_path):
    async def go():
        ctl, cars = make(tmp_path)
        owner, _ = await connected(ctl)
        await ctl.handle(owner, {"type": "set", "key": "fuel_cell", "value": True})
        viewer, _ = await client(ctl)
        reply = await ctl.handle(viewer, {"type": "set", "key": "vehicle_power_pct", "value": 50})
        assert reply["type"] == "rejected" and "view-only" in reply["msg"]
        await ctl.handle(viewer, {"type": "stop"})
        assert not ctl.sp.fuel_cell
        await ctl.shutdown()
    run(go())


def test_deadman_stops_motion_when_heartbeats_stop(tmp_path):
    async def go():
        ctl, cars = make(tmp_path, deadman_s=0.5)
        c, _ = await connected(ctl)
        await ctl.handle(c, {"type": "set", "key": "fuel_cell", "value": True})
        await ctl.handle(c, {"type": "set", "key": "vehicle_power_pct", "value": 60})
        await asyncio.sleep(1.0)             # no heartbeats
        assert ctl.sp.vehicle_power_pct == 0 and ctl.sp.fuel_cell
        assert ctl.controller_id is None
        await asyncio.sleep(0.6)
        assert cars[0].sent[-1].vehicle_power_pct == 0
        await ctl.shutdown()
    run(go())


def test_controlling_browser_leaving_stops_motion(tmp_path):
    async def go():
        ctl, _ = make(tmp_path)
        c, _ = await connected(ctl)
        await ctl.handle(c, {"type": "set", "key": "testbench_power_pct", "value": 50})
        await ctl.remove_client(c)
        assert ctl.sp.testbench_power_pct == 0
        await ctl.shutdown()
    run(go())


def test_recuperation_time_limit(tmp_path):
    async def go():
        ctl, _ = make(tmp_path, recup_limit_s=0.3)
        c, _ = await connected(ctl)
        await ctl.handle(c, {"type": "set", "key": "recuperation_pct", "value": 50})
        assert ctl.state()["timers"]["recup_left_s"] is not None
        for _ in range(20):
            await asyncio.sleep(0.1)
            ctl.heartbeat(ctl.clients[c.id])
        assert ctl.sp.recuperation_pct == 0
        assert any("Recuperation stopped" in e["msg"] for e in ctl.logs)
        await ctl.shutdown()
    run(go())


def test_link_loss_reconnects_with_motion_stopped(tmp_path):
    async def go():
        ctl, cars = make(tmp_path)
        c, _ = await connected(ctl)
        await ctl.handle(c, {"type": "set", "key": "fuel_cell", "value": True})
        await ctl.handle(c, {"type": "set", "key": "vehicle_power_pct", "value": 60})
        cars[0].link_lost.set()
        for _ in range(100):
            await asyncio.sleep(0.05)
            ctl.heartbeat(ctl.clients[c.id])
            if len(cars) == 2 and ctl.link_status == "connected":
                break
        assert len(cars) == 2 and ctl.link_status == "connected"
        assert ctl.sp.vehicle_power_pct == 0 and ctl.sp.fuel_cell
        await asyncio.sleep(0.1)
        assert cars[1].sent and cars[1].sent[0].vehicle_power_pct == 0
        await ctl.shutdown()
    run(go())


def test_changes_rejected_while_disconnected(tmp_path):
    async def go():
        ctl, _ = make(tmp_path)
        await ctl.start()
        c, _ = await client(ctl)
        reply = await ctl.handle(c, {"type": "set", "key": "fuel_cell", "value": True})
        assert reply["type"] == "rejected"
        await ctl.shutdown()
    run(go())


def test_data_acquisition_writes_original_columns(tmp_path):
    async def go():
        ctl, _ = make(tmp_path)
        c, _ = await connected(ctl)
        await ctl.handle(c, {"type": "record", "on": True})
        for _ in range(4):
            await asyncio.sleep(0.25)
            ctl.heartbeat(ctl.clients[c.id])
        await ctl.handle(c, {"type": "record", "on": False})
        await ctl.shutdown()
    run(go())
    files = list(tmp_path.glob("HyDrive-Measurement_*.csv"))
    assert len(files) == 1
    rows = list(csv.reader(files[0].open(encoding="utf-8-sig")))
    assert rows[0][:3] == ["Timestamp", "Index", "Battery voltage warning"]
    assert rows[0][-1] == "Fan Flow Rate (cm³/s)" and len(rows[0]) == 38
    assert len(rows) >= 3 and all(len(r) == 38 for r in rows)
