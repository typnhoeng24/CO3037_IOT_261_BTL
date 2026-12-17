import asyncio
import logging
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.mqtt_local import DEFAULT_OFFLINE_AFTER_S
from app.runtime import GatewayRuntime

log = logging.getLogger("api")

WEB_DIR = Path(__file__).resolve().parent / "web"


class AddNodeReq(BaseModel):
    node_id: str
    offline_after_s: float = DEFAULT_OFFLINE_AFTER_S


class CommandReq(BaseModel):
    target: int = 1
    value: int


class NodeConfigReq(BaseModel):
    mode: str | None = None
    ctrl_t_on: float | None = None
    ctrl_t_max: float | None = None
    ctrl_hyst: float | None = None


class CloudUpdateReq(BaseModel):
    host: str | None = None
    port: int | None = None
    token: str | None = None
    tls: bool | None = None
    sync_config: bool | None = None
    enabled: bool | None = None


class MqttLocalUpdateReq(BaseModel):
    host: str | None = None
    port: int | None = None
    username: str | None = None
    password: str | None = None


def create_app(runtime: GatewayRuntime) -> FastAPI:
    app = FastAPI(title="IoT Gateway Local UI", version="2.0.0")

    @app.middleware("http")
    async def no_cache_web(request, call_next):
        response = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        return response

    @app.get("/api/state")
    async def get_state() -> dict[str, Any]:
        return runtime.get_snapshot()

    @app.get("/api/commands")
    async def get_commands(limit: int = 30) -> list[dict[str, Any]]:
        limit = max(1, min(200, limit))
        return runtime.storage.get_recent_commands(limit=limit)

    @app.post("/api/nodes")
    async def add_node(req: AddNodeReq) -> dict[str, Any]:
        try:
            runtime.add_node(req.node_id, req.offline_after_s)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "node_id": req.node_id.strip()}

    @app.delete("/api/nodes/{node_id}")
    async def delete_node(node_id: str) -> dict[str, Any]:
        runtime.remove_node(node_id)
        return {"ok": True, "node_id": node_id}

    @app.post("/api/nodes/{node_id}/command")
    async def send_command(node_id: str, req: CommandReq) -> dict[str, Any]:
        try:
            return await runtime.send_manual_command(node_id, req.target, req.value)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.put("/api/nodes/{node_id}/config")
    async def update_node_config(node_id: str, req: NodeConfigReq) -> dict[str, Any]:
        try:
            applied = runtime.update_node_config(
                node_id, req.model_dump(exclude_none=True)
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "applied": applied}

    @app.put("/api/clouds/{name}")
    async def update_cloud(name: str, req: CloudUpdateReq) -> dict[str, Any]:
        try:
            res = await runtime.update_cloud(name, req.model_dump(exclude_none=True))
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, **res}

    @app.put("/api/mqtt_local")
    async def update_mqtt_local(req: MqttLocalUpdateReq) -> dict[str, Any]:
        try:
            res = runtime.update_mqtt_local(req.model_dump(exclude_none=True))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, **res}

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket) -> None:
        await ws.accept()
        tel_q = runtime.bus.subscribe("telemetry", maxsize=100)
        status_q = runtime.bus.subscribe("node_status", maxsize=100)
        state_q = runtime.bus.subscribe("actuator_state", maxsize=100)
        conn_q = runtime.bus.subscribe("connection_status", maxsize=100)
        try:
            await ws.send_json({"type": "snapshot", "data": runtime.get_snapshot()})
            while True:
                waiters = [
                    asyncio.create_task(tel_q.get()),
                    asyncio.create_task(status_q.get()),
                    asyncio.create_task(state_q.get()),
                    asyncio.create_task(conn_q.get()),
                ]
                done, pending = await asyncio.wait(
                    waiters, timeout=2.0, return_when=asyncio.FIRST_COMPLETED
                )
                for p in pending:
                    p.cancel()
                await ws.send_json({"type": "snapshot", "data": runtime.get_snapshot()})
        except (WebSocketDisconnect, asyncio.CancelledError):
            pass
        except Exception:
            log.debug("WebSocket dong dot ngot", exc_info=True)
        finally:
            runtime.bus.unsubscribe("telemetry", tel_q)
            runtime.bus.unsubscribe("node_status", status_q)
            runtime.bus.unsubscribe("actuator_state", state_q)
            runtime.bus.unsubscribe("connection_status", conn_q)

    if WEB_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

        @app.get("/")
        async def serve_index() -> FileResponse:
            return FileResponse(str(WEB_DIR / "index.html"))

    return app
