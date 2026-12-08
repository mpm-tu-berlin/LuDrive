"""End-to-end through FastAPI: static page, WebSocket protocol, downloads."""

import argparse

from fastapi.testclient import TestClient

from hydrive_ui.__main__ import build_controller
from hydrive_ui.server import create_app


def make_app(tmp_path):
    args = argparse.Namespace(sim=True, sim_off_bench=False, data_dir=tmp_path, deadman=5.0)
    return create_app(build_controller(args))


def recv_until(ws, kind, limit=200, where=lambda m: True):
    for _ in range(limit):
        msg = ws.receive_json()
        if msg["type"] == kind and where(msg):
            return msg
    raise AssertionError(f"no {kind} message")


def test_page_and_websocket_session(tmp_path):
    with TestClient(make_app(tmp_path)) as http:
        assert "HyDrive Control Suite" in http.get("/").text
        assert http.get("/vendor/echarts.min.js").status_code == 200
        with http.websocket_connect("/ws") as ws:
            hello = recv_until(ws, "hello")
            state = recv_until(ws, "state")
            assert state["controller"] == hello["client"]
            ws.send_json({"type": "scan"})
            assert recv_until(ws, "scan_state", where=lambda m: m["running"])["timeout_s"] > 0
            cars = recv_until(ws, "scan_state", where=lambda m: not m["running"])["cars"]
            assert cars and cars[0]["likely_car"]
            ws.send_json({"type": "connect", "address": cars[0]["address"]})
            while recv_until(ws, "state")["link"]["status"] != "connected":
                pass
            ws.send_json({"type": "set", "key": "eload_a", "value": 0.4})
            while recv_until(ws, "state")["setpoints"]["eload_a"] != 0.4:
                pass
            sample = recv_until(ws, "sample")["d"]
            assert {"fc_v", "sc_ws", "speed_kmh", "set"} <= sample.keys()
            ws.send_json({"type": "set", "key": "testbench_power_pct", "value": 10})
            ws.send_json({"type": "set", "key": "electrolyzer_v", "value": 4})
            assert "test bench" in recv_until(ws, "rejected")["msg"]
        assert http.get("/api/log.txt").status_code == 200
        assert http.get("/api/recordings").json() == []
        assert http.get("/api/recordings/..%2F..%2Fetc%2Fpasswd").status_code == 404


def test_reply_after_a_failed_broadcast_is_a_quiet_disconnect(tmp_path):
    # Seen on hardware: a broadcast hit the dead socket (OSError -> Starlette
    # marks it closed), then the pending reply raised WebSocketDisconnected out
    # of the handler ("Exception in ASGI application").
    import asyncio
    import json

    app = make_app(tmp_path)
    ctl = app.state.controller
    scan_started = asyncio.Event()

    async def slow_scan(on_update):
        scan_started.set()
        await asyncio.sleep(0.2)
        return []
    ctl._scan = slow_scan

    async def go():
        inbox: asyncio.Queue = asyncio.Queue()
        for m in ({"type": "websocket.connect"},
                  {"type": "websocket.receive", "text": json.dumps({"type": "scan"})}):
            inbox.put_nowait(m)
        dead = False

        async def send(message):
            if dead and message["type"] == "websocket.send":
                raise OSError("connection reset")

        async def breaker():
            nonlocal dead
            await scan_started.wait()
            dead = True
            await ctl.broadcast({"type": "ping"})      # fails, drops the client
            await asyncio.sleep(0.4)
            inbox.put_nowait({"type": "websocket.disconnect", "code": 1006})

        scope = {"type": "websocket", "path": "/ws", "headers": [], "query_string": b"",
                 "scheme": "ws", "server": ("test", 80), "client": ("test", 1),
                 "subprotocols": [], "asgi": {"version": "3.0"}}
        task = asyncio.create_task(breaker())
        await app(scope, inbox.get, send)          # must not raise
        await task
        assert ctl.clients == {}

    asyncio.run(go())
