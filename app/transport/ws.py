"""WebSocket endpoint handler (/ws and /ws/rooms/{room_id})."""

from __future__ import annotations

import logging

from aiohttp import WSMsgType, web

from app.config import Settings
from app.realtime.hub import RoomHub, WsClientSession
from app.realtime.protocol import make_error

logger = logging.getLogger("xiangqi.ws")


async def ws_handler(request: web.Request) -> web.WebSocketResponse:
    settings: Settings = request.app["settings"]
    hub: RoomHub = request.app["hub"]

    ws = web.WebSocketResponse(
        max_msg_size=settings.max_ws_msg_bytes,
        heartbeat=settings.ws_heartbeat_sec,
        receive_timeout=settings.ws_heartbeat_sec + settings.ws_pong_timeout_sec + 5.0,
    )
    await ws.prepare(request)

    session = WsClientSession(ws=ws)
    hub.register(session)

    try:
        room_id = request.match_info.get("room_id") or request.query.get("roomId")
        player_token = request.query.get("playerToken")
        as_spectator = request.query.get("asSpectator", "").lower() in ("1", "true", "yes")
        if room_id:
            await hub.join_via_query(session, room_id, player_token=player_token, as_spectator=as_spectator)

        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                await hub.handle_raw_message(session, msg.data)
            elif msg.type == WSMsgType.BINARY:
                await session.send_json(make_error("BAD_REQUEST", "Binary frames are not supported."))
            elif msg.type == WSMsgType.ERROR:
                logger.debug("WebSocket error: %s", ws.exception())
                break
    finally:
        await hub.unregister(session)

    return ws
