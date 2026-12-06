"""Async UDP LAN Discovery server running on the main asyncio event loop."""

from __future__ import annotations

import asyncio
import json
import logging
import socket
from typing import Optional, Tuple

from app.config import Settings
from app.storage.interfaces import RoomStore
from app.transport.http import build_server_info

logger = logging.getLogger("xiangqi.discovery")


class _DiscoveryProtocol(asyncio.DatagramProtocol):
    def __init__(self, settings: Settings, store: RoomStore) -> None:
        self._settings = settings
        self._store = store
        self._transport: Optional[asyncio.DatagramTransport] = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self._transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: Tuple[str, int]) -> None:
        if self._transport is None:
            return
        msg = data.decode("utf-8", errors="ignore").strip()
        if msg.startswith("XIANGQI_DISCOVER") or '"discover"' in msg:
            payload = json.dumps(
                build_server_info(self._settings, self._store),
                ensure_ascii=False,
            ).encode("utf-8")
            self._transport.sendto(payload, addr)


class LanDiscoveryServer:
    def __init__(self, settings: Settings, store: RoomStore) -> None:
        self._settings = settings
        self._store = store
        self._transport: Optional[asyncio.DatagramTransport] = None

    async def start(self) -> None:
        if not self._settings.enable_discovery:
            logger.info("LAN Discovery disabled by configuration.")
            return
        loop = asyncio.get_running_loop()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.setblocking(False)
            sock.bind(("0.0.0.0", self._settings.discovery_port))
            transport, _ = await loop.create_datagram_endpoint(
                lambda: _DiscoveryProtocol(self._settings, self._store),
                sock=sock,
            )
            self._transport = transport  # type: ignore[assignment]
            logger.info("LAN Discovery listening on UDP :%d", self._settings.discovery_port)
        except OSError as exc:
            sock.close()
            logger.warning("LAN Discovery disabled (UDP port %d: %s)", self._settings.discovery_port, exc)

    def stop(self) -> None:
        if self._transport is not None:
            self._transport.close()
            self._transport = None
