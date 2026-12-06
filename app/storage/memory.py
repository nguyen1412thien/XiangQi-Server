"""In-memory implementations of RoomStore and PubSubBus."""

from __future__ import annotations

import asyncio
import secrets
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from app.storage.interfaces import SubscriberCallback

if TYPE_CHECKING:
    from app.rooms.models import Room


class InMemoryRoomStore:
    def __init__(self) -> None:
        self._rooms: Dict[str, "Room"] = {}

    def get(self, room_id: str) -> Optional["Room"]:
        return self._rooms.get(room_id.upper())

    def put(self, room: "Room") -> None:
        self._rooms[room.room_id] = room

    def delete(self, room_id: str) -> Optional["Room"]:
        return self._rooms.pop(room_id.upper(), None)

    def exists(self, room_id: str) -> bool:
        return room_id.upper() in self._rooms

    def count(self) -> int:
        return len(self._rooms)

    def all_rooms(self) -> List["Room"]:
        return list(self._rooms.values())

    def stats(self) -> Dict[str, int]:
        total = len(self._rooms)
        waiting = 0
        playing = 0
        for room in self._rooms.values():
            if room.status == "waiting":
                waiting += 1
            elif room.status == "playing":
                playing += 1
        return {"total": total, "waiting": waiting, "playing": playing}


class InMemoryPubSubBus:
    def __init__(self) -> None:
        self._subscribers: Dict[str, Dict[str, SubscriberCallback]] = {}

    def subscribe(self, room_id: str, callback: SubscriberCallback) -> str:
        key = room_id.upper()
        sub_id = secrets.token_hex(8)
        self._subscribers.setdefault(key, {})[sub_id] = callback
        return sub_id

    def unsubscribe(self, room_id: str, sub_id: str) -> None:
        key = room_id.upper()
        subs = self._subscribers.get(key)
        if not subs:
            return
        subs.pop(sub_id, None)
        if not subs:
            self._subscribers.pop(key, None)

    async def publish(self, room_id: str, event: Dict[str, Any]) -> None:
        subs = self._subscribers.get(room_id.upper())
        if not subs:
            return
        callbacks = list(subs.values())
        if len(callbacks) == 1:
            await callbacks[0](event)
            return
        await asyncio.gather(*(cb(event) for cb in callbacks), return_exceptions=True)
