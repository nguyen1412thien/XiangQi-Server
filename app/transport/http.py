"""Minimal HTTP/REST + Static file transport with CORS and payload size limits."""

from __future__ import annotations

import json
import os
import socket
from typing import Any, Dict, List

from aiohttp import web

from app.config import Settings
from app.realtime.hub import RoomHub
from app.rooms.service import RoomService
from app.storage.file_saves import FileSaveStore
from app.storage.interfaces import RoomStore


def get_lan_ips() -> List[str]:
    ips: List[str] = []

    def add_ip(ip: str) -> None:
        if ip and not ip.startswith("127.") and ip not in ips:
            ips.append(ip)

    for target in (("10.255.255.255", 1), ("8.8.8.8", 80)):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(target)
                add_ip(s.getsockname()[0])
                break
        except OSError:
            pass

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            add_ip(info[4][0])
    except OSError:
        pass

    return ips


def build_server_info(settings: Settings, store: RoomStore) -> Dict[str, Any]:
    lan_ips = get_lan_ips()
    urls = [f"http://{ip}:{settings.port}" for ip in lan_ips]
    return {
        "ok": True,
        "service": "XiangQi-Server",
        "port": settings.port,
        "discoveryPort": settings.discovery_port,
        "lanIps": lan_ips,
        "urls": urls,
        "wsPath": "/ws",
        "rooms": store.stats(),
    }


def _json_response(data: Any, status: int = 200) -> web.Response:
    return web.Response(
        text=json.dumps(data, ensure_ascii=False),
        status=status,
        content_type="application/json",
        charset="utf-8",
        headers={"Cache-Control": "no-store"},
    )


async def _read_json_body(request: web.Request) -> Dict[str, Any]:
    raw = await request.read()
    if not raw:
        return {}
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("JSON body must be an object.")
    return data


@web.middleware
async def cors_and_error_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
    settings: Settings = request.app["settings"]

    if request.method == "OPTIONS":
        resp: web.StreamResponse = web.Response(status=204)
    else:
        try:
            resp = await handler(request)
        except web.HTTPRequestEntityTooLarge:
            resp = _json_response({"ok": False, "error": "Payload quá lớn."}, status=413)

    if not resp.prepared:
        resp.headers["Access-Control-Allow-Origin"] = settings.cors_allow_origins
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
        if request.path in ("/", "/index.html") or request.path.endswith((".html", ".css", ".js")):
            resp.headers["Cache-Control"] = "no-store, must-revalidate"

    return resp


def register_http_routes(app: web.Application) -> None:
    async def health(request: web.Request) -> web.Response:
        settings: Settings = request.app["settings"]
        store: RoomStore = request.app["room_store"]
        hub: RoomHub = request.app["hub"]
        return _json_response({
            "ok": True,
            "status": "healthy",
            "port": settings.port,
            "rooms": store.stats(),
            "activeRooms": store.count(),
            "activeWsConnections": hub.total_connections,
        })

    async def server_info(request: web.Request) -> web.Response:
        return _json_response(build_server_info(request.app["settings"], request.app["room_store"]))

    async def root(request: web.Request) -> web.Response:
        settings: Settings = request.app["settings"]
        index_path = os.path.join(settings.web_dir, "index.html")
        if os.path.isfile(index_path):
            return web.FileResponse(index_path)
        info = build_server_info(settings, request.app["room_store"])
        info["endpoints"] = [
            "/health",
            "/api/server-info",
            "/api/rooms",
            "/api/state",
            "/api/saves",
            "/ws",
        ]
        return _json_response(info)

    async def create_room(request: web.Request) -> web.Response:
        service: RoomService = request.app["room_service"]
        try:
            body = await _read_json_body(request)
            res = service.create_room(
                host_side=body.get("hostSide", "r"),
                game_time_sec=body.get("gameTimeSec", 600),
                move_timeout_sec=body.get("moveTimeoutSec", 60),
                player_name=body.get("playerName"),
            )
            if not res.ok:
                status = 429 if res.error_code == "ROOM_LIMIT_REACHED" else 400
                return _json_response({"ok": False, "error": res.error_message}, status=status)
            return _json_response({"ok": True, **res.extra, "room": res.room})
        except web.HTTPException:
            raise
        except Exception as exc:
            return _json_response({"ok": False, "error": str(exc)}, status=400)

    async def get_room(request: web.Request) -> web.Response:
        service: RoomService = request.app["room_service"]
        room_id = request.match_info["room_id"]
        state = service.get_room_state(room_id, summary_only=True)
        if not state:
            return _json_response({"ok": False, "error": "Không tìm thấy phòng."}, status=404)
        return _json_response({"ok": True, "room": state})

    async def join_room(request: web.Request) -> web.Response:
        service: RoomService = request.app["room_service"]
        room_id = request.match_info["room_id"]
        try:
            body = await _read_json_body(request)
            res = service.join_room(
                room_id,
                player_token=body.get("playerToken"),
                as_spectator=body.get("asSpectator") is True,
                player_name=body.get("playerName"),
            )
            if not res.ok:
                status = 404 if res.error_code == "ROOM_NOT_FOUND" else 400
                return _json_response({"ok": False, "error": res.error_message}, status=status)
            if res.events:
                hub = request.app.get("ws_hub") or request.app.get("hub")
                if hub is not None:
                    await hub.publish_events(res.extra.get("roomId", room_id), res)
            return _json_response({"ok": True, **res.extra, "room": res.room})
        except web.HTTPException:
            raise
        except Exception as exc:
            return _json_response({"ok": False, "error": str(exc)}, status=400)

    async def get_state(request: web.Request) -> web.Response:
        saves: FileSaveStore = request.app["save_store"]
        payload = saves.read_current_state()
        return web.Response(body=payload, status=200, content_type="application/json", charset="utf-8")

    async def sync_state(request: web.Request) -> web.Response:
        saves: FileSaveStore = request.app["save_store"]
        try:
            data = await _read_json_body(request)
            saves.write_current_state(data)
            return _json_response({"ok": True})
        except web.HTTPException:
            raise
        except Exception as exc:
            return _json_response({"ok": False, "error": str(exc)}, status=400)

    async def list_saves(request: web.Request) -> web.Response:
        saves: FileSaveStore = request.app["save_store"]
        return _json_response(saves.list_saves())

    async def create_save(request: web.Request) -> web.Response:
        saves: FileSaveStore = request.app["save_store"]
        try:
            data = await _read_json_body(request)
            save_id = saves.save_game(data)
            return _json_response({"ok": True, "id": save_id})
        except web.HTTPException:
            raise
        except Exception as exc:
            return _json_response({"ok": False, "error": str(exc)}, status=400)

    async def delete_save(request: web.Request) -> web.Response:
        saves: FileSaveStore = request.app["save_store"]
        save_id = request.match_info["save_id"]
        try:
            saves.delete_save(save_id)
            return _json_response({"ok": True})
        except ValueError as exc:
            return _json_response({"ok": False, "error": str(exc)}, status=400)

    app.router.add_get("/", root)
    app.router.add_get("/health", health)
    app.router.add_get("/api/server-info", server_info)
    app.router.add_post("/api/rooms", create_room)
    app.router.add_get("/api/rooms/{room_id}", get_room)
    app.router.add_post("/api/rooms/{room_id}/join", join_room)
    app.router.add_get("/api/state", get_state)
    app.router.add_post("/api/sync", sync_state)
    app.router.add_get("/api/saves", list_saves)
    app.router.add_post("/api/saves", create_save)
    app.router.add_delete("/api/saves/{save_id}", delete_save)

    settings: Settings = app["settings"]
    if os.path.isdir(settings.web_dir):
        app.router.add_static("/", settings.web_dir, show_index=False)
