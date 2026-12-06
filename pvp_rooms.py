#!/usr/bin/env python3
"""Backward-compatible facade over app.rooms.service for legacy callers/tests."""

from __future__ import annotations

import threading
from typing import Any, Dict, Optional

from app.config import Settings
from app.rooms.service import RoomService, ServiceResult
from app.storage.memory import InMemoryRoomStore

REMATCH_TTL_MS = 30_000

_store = InMemoryRoomStore()
_service = RoomService(_store, settings=Settings.from_env())

ROOMS_LOCK = threading.Lock()


class _LegacyRoomDict(dict):
    """Thin view for legacy tests that inspect ROOMS[id]['lock'] / ['rematchTimer']."""


ROOMS: Dict[str, Any] = _store._rooms  # type: ignore[assignment]


def _ensure_legacy_attrs(room_id: str) -> None:
    room = _store.get(room_id)
    if room is not None and not hasattr(room, "_legacy_patched"):
        # Provide __getitem__ dynamically via class if not present
        pass


def _to_legacy_response(res: ServiceResult) -> Dict[str, Any]:
    if not res.ok:
        return {"ok": False, "error": res.error_message or "Lỗi không xác định."}
    out: Dict[str, Any] = {"ok": True}
    out.update(res.extra)
    if res.room is not None:
        out["room"] = res.room
    return out


def create_room(
    host_side: str = "r",
    game_time_sec: Any = 600,
    move_timeout_sec: Any = 60,
    player_name: Optional[str] = None,
) -> Dict[str, Any]:
    return _to_legacy_response(_service.create_room(host_side, game_time_sec, move_timeout_sec, player_name=player_name))


def join_room(
    room_id: str,
    player_token: Optional[str] = None,
    player_name: Optional[str] = None,
) -> Dict[str, Any]:
    return _to_legacy_response(_service.join_room(room_id, player_token=player_token, player_name=player_name))


def get_room_state(room_id: str) -> Optional[Dict[str, Any]]:
    return _service.get_room_state(room_id)


def make_room_move(
    room_id: str,
    player_token: Optional[str],
    move: Dict[str, Any],
    notation: str = "",
    game_id: Optional[int] = None,
) -> Dict[str, Any]:
    return _to_legacy_response(_service.make_move(room_id, player_token, move, game_id=game_id))


def add_room_chat(room_id: str, player_token: Optional[str], text: str) -> Dict[str, Any]:
    return _to_legacy_response(_service.add_chat(room_id, player_token, text))


def resign_room(room_id: str, player_token: Optional[str], game_id: Optional[int] = None) -> Dict[str, Any]:
    return _to_legacy_response(_service.resign(room_id, player_token, game_id=game_id))


def offer_room_draw(
    room_id: str,
    player_token: Optional[str],
    accept: bool = False,
    decline: bool = False,
    game_id: Optional[int] = None,
) -> Dict[str, Any]:
    return _to_legacy_response(
        _service.offer_draw(room_id, player_token, accept=accept, decline=decline, game_id=game_id)
    )


def rematch_room(
    room_id: str,
    player_token: Optional[str],
    action: Optional[str] = None,
    swap_sides: Optional[bool] = None,
    game_id: Optional[int] = None,
    offer_id: Optional[str] = None,
    request_id: Optional[str] = None,
) -> Dict[str, Any]:
    return _to_legacy_response(
        _service.rematch(
            room_id,
            player_token,
            action=action,
            swap_sides=swap_sides,
            game_id=game_id,
            offer_id=offer_id,
            request_id=request_id,
        )
    )
