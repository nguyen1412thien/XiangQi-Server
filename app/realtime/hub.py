"""RoomHub: manages WebSocket connections per room, presence, and delta broadcasts."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any, Dict, Optional, Set

from aiohttp import WSCloseCode, web

from app.config import Settings
from app.realtime.protocol import ProtocolError, make_ack, make_error, make_pong, parse_ws_message
from app.rooms.service import RoomService, ServiceResult
from app.storage.interfaces import PubSubBus

logger = logging.getLogger("xiangqi.hub")


@dataclass(eq=False)
class WsClientSession:
    ws: web.WebSocketResponse
    room_id: Optional[str] = None
    player_token: Optional[str] = None
    role: Optional[str] = None
    side: Optional[str] = None
    sub_id: Optional[str] = None

    async def send_json(self, payload: Dict[str, Any]) -> None:
        if self.ws.closed:
            return
        try:
            await self.ws.send_str(json.dumps(payload, ensure_ascii=False))
        except (ConnectionResetError, RuntimeError, OSError):
            pass


class RoomHub:
    def __init__(self, service: RoomService, pubsub: PubSubBus, settings: Settings) -> None:
        self.service = service
        self.pubsub = pubsub
        self.settings = settings
        self._sessions: Set[WsClientSession] = set()
        self._room_sessions: Dict[str, Set[WsClientSession]] = {}

    @property
    def total_connections(self) -> int:
        return len(self._sessions)

    def register(self, session: WsClientSession) -> None:
        self._sessions.add(session)

    async def unregister(self, session: WsClientSession) -> None:
        self._sessions.discard(session)
        await self._detach_from_room(session)

    async def close_all(self) -> None:
        sessions = list(self._sessions)
        if not sessions:
            return
        await asyncio.gather(
            *(s.ws.close(code=WSCloseCode.GOING_AWAY, message=b"Server shutting down") for s in sessions if not s.ws.closed),
            return_exceptions=True,
        )
        for s in sessions:
            await self.unregister(s)

    def _seat_still_connected(self, room_id: str, seat: Optional[str]) -> bool:
        if seat not in ("host", "guest"):
            return False
        for s in self._room_sessions.get(room_id, ()):
            if s.role == seat:
                return True
        return False

    async def _detach_from_room(self, session: WsClientSession) -> None:
        room_id = session.room_id
        if not room_id:
            return
        if session.sub_id:
            self.pubsub.unsubscribe(room_id, session.sub_id)
            session.sub_id = None

        room_set = self._room_sessions.get(room_id)
        if room_set is not None:
            room_set.discard(session)
            if not room_set:
                self._room_sessions.pop(room_id, None)

        prev_role = session.role
        session.room_id = None
        session.player_token = None
        session.role = None
        session.side = None

        online = self._seat_still_connected(room_id, prev_role)
        presence_event = self.service.set_presence(room_id, prev_role, online=online, conn_delta=-1)
        if presence_event:
            await self.pubsub.publish(room_id, presence_event)

    async def _attach_to_room(
        self,
        session: WsClientSession,
        room_id: str,
        player_token: Optional[str],
        role: Optional[str],
        side: Optional[str],
    ) -> Optional[str]:
        norm_id = room_id.upper()
        if session.room_id == norm_id and session.role == role and session.player_token == player_token:
            return None

        if session.room_id:
            await self._detach_from_room(session)

        room_set = self._room_sessions.setdefault(norm_id, set())
        if len(room_set) >= self.settings.max_connections_per_room:
            return "Phòng đã đạt giới hạn kết nối đồng thời."

        async def _on_event(event: Dict[str, Any]) -> None:
            await session.send_json(event)

        session.room_id = norm_id
        session.player_token = player_token
        session.role = role
        session.side = side
        session.sub_id = self.pubsub.subscribe(norm_id, _on_event)
        room_set.add(session)

        presence_event = self.service.set_presence(norm_id, role, online=True, conn_delta=1)
        if presence_event:
            await self.pubsub.publish(norm_id, presence_event)
        return None

    async def publish_events(self, room_id: str, res: ServiceResult) -> None:
        await self._publish_events(room_id, res)

    async def _publish_events(self, room_id: str, result: ServiceResult) -> None:
        for ev in result.events:
            await self.pubsub.publish(room_id, ev)

    async def join_via_query(
        self,
        session: WsClientSession,
        room_id: str,
        player_token: Optional[str] = None,
        as_spectator: bool = False,
    ) -> None:
        res = self.service.join_room(room_id, player_token=player_token, as_spectator=as_spectator)
        if not res.ok:
            await session.send_json(make_error(res.error_code or "BAD_REQUEST", res.error_message or "Failed"))
            return
        extra = res.extra
        err = await self._attach_to_room(
            session,
            extra["roomId"],
            extra.get("playerToken"),
            extra.get("role"),
            extra.get("side"),
        )
        if err:
            await session.send_json(make_error("ROOM_FULL", err))
            return
        await self._publish_events(extra["roomId"], res)
        await session.send_json({
            "type": "room.snapshot",
            "role": extra.get("role"),
            "side": extra.get("side"),
            "playerToken": extra.get("playerToken"),
            **(res.room or {}),
        })

    async def handle_raw_message(self, session: WsClientSession, raw_text: str) -> None:
        request_id: Optional[str] = None
        try:
            msg_type, request_id, data = parse_ws_message(raw_text)
        except ProtocolError as exc:
            await session.send_json(make_error(exc.code, exc.message, exc.request_id))
            return

        if msg_type == "ping":
            await session.send_json(make_pong(data.get("clientNowMs")))
            return

        if msg_type == "room.create":
            res = self.service.create_room(
                host_side=data.get("hostSide", "r"),
                game_time_sec=data.get("gameTimeSec", 600),
                move_timeout_sec=data.get("moveTimeoutSec", 60),
                player_name=data.get("playerName"),
            )
            if not res.ok:
                await session.send_json(
                    make_error(res.error_code or "BAD_REQUEST", res.error_message or "Create failed", request_id)
                )
                return
            extra = res.extra
            err = await self._attach_to_room(
                session,
                extra["roomId"],
                extra.get("playerToken"),
                extra.get("role"),
                extra.get("side"),
            )
            if err:
                await session.send_json(make_error("ROOM_FULL", err, request_id))
                return
            if request_id is not None:
                await session.send_json(make_ack(request_id, **extra))
            await session.send_json({
                "type": "room.snapshot",
                "role": extra.get("role"),
                "side": extra.get("side"),
                "playerToken": extra.get("playerToken"),
                **(res.room or {}),
            })
            if extra.get("role") == "guest" and (res.room or {}).get("status") == "playing":
                await self.pubsub.publish(extra["roomId"], {
                    "type": "room.snapshot",
                    **(res.room or {}),
                })
            return

        if msg_type == "room.join":
            room_id = data.get("roomId") or session.room_id
            if not isinstance(room_id, str) or not room_id:
                await session.send_json(make_error("BAD_REQUEST", "Missing roomId.", request_id))
                return
            token = data.get("playerToken")
            as_spectator = data.get("asSpectator") is True
            res = self.service.join_room(
                room_id,
                player_token=token,
                as_spectator=as_spectator,
                player_name=data.get("playerName"),
            )
            if not res.ok:
                await self._publish_events(room_id, res)
                await session.send_json(
                    make_error(res.error_code or "BAD_REQUEST", res.error_message or "Join failed", request_id)
                )
                return
            extra = res.extra
            err = await self._attach_to_room(
                session,
                extra["roomId"],
                extra.get("playerToken"),
                extra.get("role"),
                extra.get("side"),
            )
            if err:
                await session.send_json(make_error("ROOM_FULL", err, request_id))
                return
            await self._publish_events(extra["roomId"], res)
            if request_id is not None:
                await session.send_json(make_ack(request_id, **extra))
            await session.send_json({
                "type": "room.snapshot",
                "role": extra.get("role"),
                "side": extra.get("side"),
                "playerToken": extra.get("playerToken"),
                **(res.room or {}),
            })
            if extra.get("role") == "guest" and (res.room or {}).get("status") == "playing":
                await self.pubsub.publish(extra["roomId"], {
                    "type": "room.snapshot",
                    **(res.room or {}),
                })
            return

        # All remaining actions require an attached room (or explicit roomId + playerToken)
        room_id = data.get("roomId") or session.room_id
        token = data.get("playerToken") or session.player_token
        if not isinstance(room_id, str) or not room_id:
            await session.send_json(make_error("BAD_REQUEST", "Not joined to a room.", request_id))
            return

        if msg_type == "game.move":
            res = self.service.make_move(
                room_id,
                token,
                data.get("move") if isinstance(data.get("move"), dict) else {},
                game_id=data.get("gameId"),
            )
        elif msg_type == "game.resign":
            res = self.service.resign(room_id, token, game_id=data.get("gameId"))
        elif msg_type == "game.draw_offer":
            res = self.service.offer_draw(room_id, token, accept=False, decline=False, game_id=data.get("gameId"))
        elif msg_type == "game.draw_respond":
            accept = data.get("accept") is True
            res = self.service.offer_draw(
                room_id, token, accept=accept, decline=not accept, game_id=data.get("gameId")
            )
        elif msg_type == "game.rematch":
            res = self.service.rematch(
                room_id,
                token,
                action=data.get("action"),
                swap_sides=data.get("swapSides"),
                game_id=data.get("gameId"),
                offer_id=data.get("offerId"),
                request_id=request_id,
            )
        elif msg_type == "chat.send":
            res = self.service.add_chat(room_id, token, data.get("text", ""))
        else:
            await session.send_json(make_error("BAD_REQUEST", f"Unknown message type: {msg_type}", request_id))
            return

        await self._publish_events(room_id, res)
        if not res.ok:
            await session.send_json(
                make_error(res.error_code or "BAD_REQUEST", res.error_message or "Action failed", request_id)
            )
            return

        if request_id is not None:
            await session.send_json(make_ack(request_id, version=(res.room or {}).get("version")))
