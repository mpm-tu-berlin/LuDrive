"""FastAPI app: static UI, one WebSocket per browser, a few download routes."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from .controller import Controller

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"


def create_app(controller: Controller) -> FastAPI:
    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        await controller.start()
        yield
        await controller.shutdown()

    app = FastAPI(title="HyDrive Control Suite", lifespan=lifespan)
    app.state.controller = controller

    @app.websocket("/ws")
    async def ws(socket: WebSocket) -> None:
        await socket.accept()
        lock = asyncio.Lock()

        async def send(msg: dict) -> None:
            async with lock:
                try:
                    await socket.send_text(json.dumps(msg, separators=(",", ":")))
                except RuntimeError as e:
                    # The browser went away while we were answering it (Starlette
                    # raises RuntimeError / its subclass WebSocketDisconnected).
                    raise WebSocketDisconnect(1006) from e

        client = controller.add_client(send)
        try:
            await send({"type": "hello", "client": client.id})
            await send({"type": "history", "samples": list(controller.history),
                        "logs": list(controller.logs)})
            await send(controller.scan_message())
            await controller.broadcast_state()
            while True:
                try:
                    msg = json.loads(await socket.receive_text())
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                reply = await controller.handle(client, msg)
                if reply:
                    await send(reply)
        except WebSocketDisconnect:
            pass
        finally:
            await controller.remove_client(client)

    @app.get("/api/recordings")
    async def recordings() -> list[dict]:
        return controller.recorder.list()

    @app.get("/api/recordings/{name}")
    async def recording(name: str) -> FileResponse:
        path = (controller.recorder.directory / name).resolve()
        if (path.parent != controller.recorder.directory.resolve() or not path.is_file()
                or not name.endswith(".csv")):
            raise HTTPException(404, "No such recording")
        return FileResponse(path, media_type="text/csv", filename=name)

    @app.get("/api/log.txt")
    async def log_txt() -> PlainTextResponse:
        lines = [f"{datetime.fromtimestamp(e['t'] / 1000):%Y-%m-%d %H:%M:%S}  "
                 f"{e['level'].upper():8s} {e['msg']}" for e in controller.logs]
        name = datetime.now().strftime("HyDrive-Log_%y-%m-%d_%H%M%S.txt")
        return PlainTextResponse("\n".join(lines) + "\n",
                                 headers={"Content-Disposition": f'attachment; filename="{name}"'})

    app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
    return app
