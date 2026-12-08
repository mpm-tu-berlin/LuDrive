"""The car controller: owns the one BLE link and everything safety-related.

* One I/O task does ALL radio traffic in sequence (command write, then
  telemetry read), so writes and reads never race each other - one of the
  causes of the original app's flakiness.
* The current command is re-sent every KEEPALIVE_S (and at once on change).
* Dead-man switch: the browser that holds control must send heartbeats; if
  they stop (tab closed, laptop asleep, network gone) motion and electrolyzer
  are stopped. Any browser can trigger the emergency STOP.
* Timers from the manual: recuperation <= 4 min, electrolyzer auto-off.
* The car keeps its last command when the link drops (no firmware failsafe),
  so on reconnect the controller first sends a motion-stopped command.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
import time
from collections import deque
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Awaitable, Callable, Protocol

from hydrive.ble import HyDriveError, LinkLost
from hydrive.measurements import measurements
from hydrive.protocol import Command, Telemetry

from . import rules
from .datalog import Recorder
from .rules import Rejected, Setpoints

log = logging.getLogger(__name__)

KEEPALIVE_S = 0.5
IO_ERRORS_BEFORE_RECONNECT = 3
HISTORY_SECONDS = 600
ADVICE_COOLDOWN_S = 15.0   # the same advice (e.g. "not on the bench") at most this often


class CarLink(Protocol):
    link_lost: asyncio.Event

    async def connect(self) -> None: ...
    async def disconnect(self) -> None: ...
    async def send(self, cmd: Command) -> bytes: ...
    async def read_telemetry(self) -> Telemetry: ...


@dataclass
class Client:
    id: str
    send: Callable[[dict], Awaitable[None]]
    last_heartbeat: float = field(default_factory=time.monotonic)
    lang: str = "en"


class Controller:
    def __init__(self, *, open_link: Callable[[str | None], Awaitable[CarLink]],
                 scan: Callable[[Callable[[list[dict]], None]], Awaitable[list[dict]]],
                 data_dir: Path, deadman_s: float = 2.0, simulated: bool = False,
                 scan_timeout_s: float = 8.0,
                 recup_limit_s: float = rules.RECUP_LIMIT_S,
                 electrolyzer_timeout_s: float = rules.ELECTROLYZER_TIMEOUT_S) -> None:
        self._open_link = open_link
        self._scan = scan
        self.data_dir = data_dir
        self.deadman_s = deadman_s
        self.simulated = simulated
        self.recup_limit_s = recup_limit_s
        self.elz_timeout_s = electrolyzer_timeout_s
        self.scan_timeout_s = scan_timeout_s

        self.sp = Setpoints()
        self.link: CarLink | None = None
        self.link_status = "disconnected"   # disconnected|connecting|connected|reconnecting|error
        self.link_error: str | None = None
        self.address: str | None = None
        self.firmware: dict | None = None
        self.last: dict | None = None        # last sample
        self.bench_connected: bool | None = None

        self.clients: dict[str, Client] = {}
        self.controller_id: str | None = None
        self._ids = itertools.count(1)

        self.history: deque[dict] = deque(maxlen=int(HISTORY_SECONDS / 0.1))
        self.logs: deque[dict] = deque(maxlen=500)
        self.recorder = Recorder(data_dir)

        self._io_task: asyncio.Task | None = None
        self._dirty = asyncio.Event()
        self._want_connected = False
        self._brake_since: float | None = None
        self._elz_since: float | None = None
        self._watchdog_task: asyncio.Task | None = None
        self._bg: set[asyncio.Task] = set()
        self._scan_task: asyncio.Task | None = None
        self.scan_state: dict = {"running": False, "timeout_s": scan_timeout_s,
                                 "cars": [], "error": None}
        self._last_note: dict[str, float] = {}   # advice text -> last time shown

    def _spawn(self, coro) -> None:
        t = asyncio.get_running_loop().create_task(coro)
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)

    # -- lifecycle -------------------------------------------------------------
    async def start(self) -> None:
        self._watchdog_task = asyncio.create_task(self._watchdog(), name="watchdog")
        self.note("info", "HyDrive Control Suite started" + (" (simulated car)" if self.simulated else ""))

    async def shutdown(self) -> None:
        if self._watchdog_task:
            self._watchdog_task.cancel()
        await self._cancel_scan()
        await self.disconnect(reason="server shutting down")
        self.recorder.stop()

    # -- clients -------------------------------------------------------------
    def add_client(self, send: Callable[[dict], Awaitable[None]]) -> Client:
        c = Client(id=f"c{next(self._ids)}", send=send)
        self.clients[c.id] = c
        if self.controller_id is None:
            self.controller_id = c.id
        return c

    async def remove_client(self, c: Client) -> None:
        self.clients.pop(c.id, None)
        if self.controller_id == c.id:
            self.controller_id = None
            await self._operator_gone("the controlling browser disconnected")
        await self.broadcast_state()

    def heartbeat(self, c: Client) -> None:
        c.last_heartbeat = time.monotonic()

    async def take_control(self, c: Client) -> None:
        prev = self.controller_id
        self.controller_id = c.id
        c.last_heartbeat = time.monotonic()
        if prev and prev != c.id:
            self.note("warning", f"Control moved to another browser ({c.id}).")
        await self.broadcast_state()

    async def release_control(self, c: Client) -> None:
        if self.controller_id == c.id:
            self.controller_id = None
            await self._operator_gone("control was released")
            await self.broadcast_state()

    def _require_control(self, c: Client) -> None:
        if self.controller_id != c.id:
            raise Rejected("This browser is in view-only mode. Click 'Take control' first.")

    async def _operator_gone(self, why: str) -> None:
        stopped = rules.motion_stopped(self.sp)
        if stopped != self.sp:
            self.note("warning", f"Motion and electrolyzer stopped: {why}.")
            self._set_sp(stopped)

    async def _watchdog(self) -> None:
        while True:
            await asyncio.sleep(0.25)
            cid = self.controller_id
            c = self.clients.get(cid) if cid else None
            if c and time.monotonic() - c.last_heartbeat > self.deadman_s:
                self.controller_id = None
                await self._operator_gone(
                    f"no heartbeat from the controlling browser for {self.deadman_s:.1f} s")
                await self.broadcast_state()

    # -- messages / logging -----------------------------------------------------
    def note(self, level: str, msg: str) -> None:
        entry = {"t": int(time.time() * 1000), "level": level, "msg": msg}
        self.logs.append(entry)
        getattr(log, "warning" if level == "warning" else "error" if level == "error" else "info")(msg)
        self._spawn(self.broadcast({"type": "log", "entry": entry}))

    def advise(self, msg: str, cooldown_s: float = ADVICE_COOLDOWN_S) -> None:
        """A warning that repeats while a slider is dragged: show it once per cooldown."""
        now = time.monotonic()
        if now - self._last_note.get(msg, -cooldown_s) >= cooldown_s:
            self._last_note[msg] = now
            self.note("warning", msg)

    async def broadcast(self, msg: dict) -> None:
        dead = []
        for c in list(self.clients.values()):
            try:
                await asyncio.wait_for(c.send(msg), 1.0)
            except Exception:
                dead.append(c)
        for c in dead:
            await self.remove_client(c)

    def state(self) -> dict:
        now = time.monotonic()
        rec = self.recorder
        return {
            "type": "state",
            "simulated": self.simulated,
            "link": {"status": self.link_status, "error": self.link_error,
                     "address": self.address},
            "controller": self.controller_id,
            "setpoints": self.sp.as_dict(),
            "timers": {
                "recup_left_s": (max(0.0, self.recup_limit_s - (now - self._brake_since))
                                 if self._brake_since is not None else None),
                "elz_left_s": (max(0.0, self.elz_timeout_s - (now - self._elz_since))
                               if self._elz_since is not None else None),
            },
            "recording": {"active": rec.active, "file": rec.path.name if rec.path else None,
                          "started": rec.started, "rows": rec.rows},
            "firmware": self.firmware,
            "limits": rules.LIMITS,
            "deadman_s": self.deadman_s,
        }

    async def broadcast_state(self) -> None:
        await self.broadcast(self.state())

    # -- operator actions -------------------------------------------------------
    async def handle(self, c: Client, msg: dict[str, Any]) -> dict | None:
        """Process one client message. Returns an optional direct reply."""
        kind = msg.get("type")
        self.heartbeat(c)
        try:
            if kind == "hb":
                return None
            if kind == "stop":                   # allowed for every client
                await self.emergency_stop(by=c.id)
            elif kind == "take_control":
                await self.take_control(c)
            elif kind == "release_control":
                await self.release_control(c)
            elif kind == "lang":
                c.lang = "de" if msg.get("lang") == "de" else "en"
            elif kind == "set":
                self._require_control(c)
                await self.set(str(msg.get("key")), msg.get("value"))
            elif kind == "scan":
                self._require_control(c)
                await self.start_scan()
            elif kind == "connect":
                self._require_control(c)
                await self.connect(msg.get("address") or None)
            elif kind == "disconnect":
                self._require_control(c)
                await self.disconnect(reason="disconnected by the operator")
            elif kind == "record":
                self._require_control(c)
                await self.record(bool(msg.get("on")), lang=c.lang)
            else:
                raise Rejected(f"Unknown message type {kind!r}")
        except Rejected as e:
            return {"type": "rejected", "msg": str(e), "request": msg}
        except HyDriveError as e:
            self.note("error", str(e))
            return {"type": "rejected", "msg": str(e), "request": msg}
        return None

    async def set(self, key: str, value: Any) -> None:
        if self.link_status != "connected":
            raise Rejected("Not connected to a car.")
        new, notes = rules.apply_change(self.sp, key, value, bench_connected=self.bench_connected)
        for n in notes:
            self.advise(n)
        self._log_switches(self.sp, new)
        self._set_sp(new)
        await self.broadcast_state()

    def _log_switches(self, old: Setpoints, new: Setpoints) -> None:
        names = {"fuel_cell": "Fuel cell", "supercap": "Supercap", "coasting": "Coasting",
                 "reverse": "Reverse gear", "charge_battery": "System battery charging"}
        for key, name in names.items():
            if getattr(old, key) != getattr(new, key):
                self.note("info", f"{name} {'on' if getattr(new, key) else 'off'}.")
        if old.electrolyzer_on != new.electrolyzer_on:
            self.note("info", f"Electrolyzer {'on' if new.electrolyzer_on else 'off'}"
                              + (f" ({new.electrolyzer_v:.2f} V)." if new.electrolyzer_on else "."))

    def _set_sp(self, new: Setpoints) -> None:
        now = time.monotonic()
        if new.brake and not self.sp.brake:
            self._brake_since = now
        elif not new.brake:
            self._brake_since = None
        if new.electrolyzer_on and not self.sp.electrolyzer_on:
            self._elz_since = now
        elif not new.electrolyzer_on:
            self._elz_since = None
        self.sp = new
        self._dirty.set()

    async def emergency_stop(self, by: str = "") -> None:
        self._set_sp(rules.all_off(self.sp))
        self.note("warning", "STOP: everything switched off" + (f" (by {by})" if by else "") + ".")
        await self.broadcast_state()

    async def record(self, on: bool, lang: str = "en") -> None:
        if on and not self.recorder.active:
            path = self.recorder.start(lang)
            self.note("info", f"Data acquisition started: {path}")
        elif not on and self.recorder.active:
            path = self.recorder.stop()
            self.note("info", f"Data acquisition stopped ({path.name if path else ''}).")
        await self.broadcast_state()

    def _check_timers(self) -> None:
        now = time.monotonic()
        if self._brake_since is not None and now - self._brake_since > self.recup_limit_s:
            self.note("warning", f"Recuperation stopped after {self.recup_limit_s / 60:.0f} min "
                                 "to protect the motor (manual 5.3.3).")
            self._set_sp(replace(self.sp, recuperation_pct=0.0, coasting=False,
                                       testbench_power_pct=0.0 if self.sp.coasting
                                       else self.sp.testbench_power_pct))
            self._spawn(self.broadcast_state())
        if self._elz_since is not None and now - self._elz_since > self.elz_timeout_s:
            self.note("info", f"Electrolyzer switched off after {self.elz_timeout_s / 60:.0f} min "
                              "(automatic timeout).")
            self._set_sp(replace(self.sp, electrolyzer_v=0.0))
            self._spawn(self.broadcast_state())

    # -- scanning -----------------------------------------------------------------
    # The scan runs as a task, so the browser's messages (heartbeats included)
    # keep flowing while it runs; progress goes to every browser.
    def scan_message(self) -> dict:
        return {"type": "scan_state", **self.scan_state}

    async def start_scan(self) -> None:
        if self._scan_task and not self._scan_task.done():
            await self.broadcast(self.scan_message())     # already running: show its progress
            return
        if self._io_task and not self._io_task.done():
            raise Rejected("Disconnect from the car before scanning.")
        self.scan_state = {"running": True, "timeout_s": self.scan_timeout_s,
                           "cars": [], "error": None}
        self._scan_task = asyncio.create_task(self._run_scan(), name="scan")
        await self.broadcast(self.scan_message())

    async def _run_scan(self) -> None:
        last = 0.0

        def on_update(cars: list[dict]) -> None:
            nonlocal last
            self.scan_state["cars"] = cars
            now = time.monotonic()
            if now - last >= 0.5:
                last = now
                self._spawn(self.broadcast(self.scan_message()))

        try:
            self.scan_state["cars"] = await self._scan(on_update)
        except asyncio.CancelledError:
            pass
        except HyDriveError as e:
            self.scan_state["error"] = str(e)
            self.note("error", str(e))
        except Exception as e:  # noqa: BLE001
            log.exception("scan failed")
            self.scan_state["error"] = f"Bluetooth scan failed: {e!r}"
            self.note("error", self.scan_state["error"])
        finally:
            self.scan_state["running"] = False
            self._spawn(self.broadcast(self.scan_message()))

    async def _cancel_scan(self) -> None:
        task, self._scan_task = self._scan_task, None
        if task and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    # -- link management -----------------------------------------------------
    async def connect(self, address: str | None) -> None:
        if self._io_task and not self._io_task.done():
            raise Rejected("Already connected or connecting. Disconnect first.")
        await self._cancel_scan()   # the OS stacks do not like scanning while connecting
        self.address = address
        self._want_connected = True
        self._io_task = asyncio.create_task(self._run_link(), name="car-io")

    async def disconnect(self, reason: str = "") -> None:
        self._want_connected = False
        task, self._io_task = self._io_task, None
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        await self._close_link(send_stop=True)
        if self.link_status != "disconnected":
            self.note("info", "Disconnected" + (f": {reason}" if reason else "."))
        self._set_status("disconnected")
        await self.broadcast_state()

    async def _close_link(self, send_stop: bool) -> None:
        link, self.link = self.link, None
        if not link:
            return
        if send_stop and not link.link_lost.is_set():
            # Leave the car in a safe state: same as the original's default command.
            self._set_sp(rules.all_off(self.sp))
            for _ in range(3):
                try:
                    await asyncio.wait_for(link.send(self.sp.to_command()), 2.0)
                    break
                except Exception as e:  # noqa: BLE001
                    log.warning("stop on disconnect failed: %r", e)
        with contextlib.suppress(Exception):
            await link.disconnect()

    def _set_status(self, status: str, error: str | None = None) -> None:
        self.link_status = status
        self.link_error = error

    async def _run_link(self) -> None:
        backoff = 1.0
        first = True
        while self._want_connected:
            self._set_status("connecting" if first else "reconnecting")
            await self.broadcast_state()
            try:
                self.link = await self._open_link(self.address)
                await self.link.connect()
            except HyDriveError as e:
                self.link = None
                self._set_status("error", str(e))
                self.note("error", str(e))
                await self.broadcast_state()
                if first:      # nothing to protect yet: let the operator decide
                    self._want_connected = False
                    return
                await asyncio.sleep(backoff)
                backoff = min(10.0, backoff * 2)
                continue
            if not first:
                # The car kept running on its last command while we were away.
                self._set_sp(rules.motion_stopped(self.sp))
                self.note("warning", "Reconnected. Motion and electrolyzer were set to stop.")
            else:
                self._set_sp(rules.all_off(self.sp))   # a fresh session starts all-off
                self.note("info", "Connected to the car" + (f" ({self.address})" if self.address else "") + ".")
            first = False
            backoff = 1.0
            self._set_status("connected")
            await self.broadcast_state()
            try:
                await self._io_loop(self.link)
            except asyncio.CancelledError:
                raise
            except HyDriveError as e:
                self.note("error", f"Connection to the car lost: {e}")
            except Exception as e:  # noqa: BLE001 - keep the controller alive
                log.exception("I/O loop crashed")
                self.note("error", f"Internal error in the car I/O loop: {e!r}")
            await self._close_link(send_stop=False)
            self.bench_connected = None
            if self._want_connected:
                self._set_status("reconnecting", "link lost")
                await self.broadcast_state()
                await asyncio.sleep(backoff)

    async def _io_loop(self, link: CarLink) -> None:
        last_send = 0.0
        last_read = 0.0
        errors = 0
        while True:
            if link.link_lost.is_set():
                raise LinkLost("The car disconnected (out of range or switched off?). "
                               "The car KEEPS ITS LAST COMMAND - if it moves, switch it off.")
            now = time.monotonic()
            self._check_timers()
            try:
                if self._dirty.is_set() or now - last_send >= KEEPALIVE_S:
                    self._dirty.clear()
                    await link.send(self.sp.to_command())
                    last_send = time.monotonic()
                period = self.sp.sample_period_s
                if now - last_read >= period:
                    last_read = time.monotonic()
                    tel = await link.read_telemetry()
                    self._on_telemetry(tel)
                errors = 0
            except LinkLost:
                raise
            except HyDriveError as e:
                errors += 1
                self.note("warning", f"{e} ({errors}/{IO_ERRORS_BEFORE_RECONNECT})")
                if errors >= IO_ERRORS_BEFORE_RECONNECT:
                    raise LinkLost(f"{errors} consecutive radio errors") from e
            # Sleep until the next deadline, but wake at once on a setpoint change.
            nxt = min(last_send + KEEPALIVE_S, last_read + self.sp.sample_period_s)
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._dirty.wait(), max(0.01, nxt - time.monotonic()))

    def _on_bench_change(self, on_bench: bool) -> None:
        was = self.bench_connected
        self.bench_connected = on_bench
        if was is not None and was != on_bench:
            self.note("info", "Car is on the test bench." if on_bench
                      else "Car left the test bench.")

    def _on_telemetry(self, tel: Telemetry) -> None:
        m = measurements(tel)
        m["t"] = int(time.time() * 1000)
        self._on_bench_change(m["testbench_connected"])
        m["set"] = self.sp.as_dict()
        fw = {"protocol": tel.rev_protocol, "ble": tel.rev_fw_ble,
              "energy_mgmt": tel.rev_fw_energy_mgmt, "teststand": tel.rev_fw_teststand}
        if fw != self.firmware:
            self.firmware = fw
            self._spawn(self.broadcast_state())
        if self.last and m["error_code"] and m["error_code"] != self.last.get("error_code"):
            self.note("error", f"Car reports: {m['error_text']} (code {m['error_code']}).")
        self.last = m
        self.history.append(m)
        self.recorder.write(m)
        self._spawn(self.broadcast({"type": "sample", "d": m}))
