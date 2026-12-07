"""Application bootstrap, dependency wiring, structured logging, and graceful shutdown."""

from __future__ import annotations

import logging
import sys
from typing import Optional

from aiohttp import web

from app.config import Settings
from app.realtime.hub import RoomHub
from app.rooms.scheduler import RoomScheduler
from app.rooms.service import RoomService
from app.storage.file_saves import FileSaveStore
from app.storage.memory import InMemoryPubSubBus, InMemoryRoomStore
from app.transport.discovery import LanDiscoveryServer
from app.transport.http import build_server_info, cors_and_error_middleware, register_http_routes
from app.transport.ws import ws_handler


def configure_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
        stream=sys.stdout,
    )


def create_app(settings: Optional[Settings] = None) -> web.Application:
    cfg = settings or Settings.from_env()
    configure_logging(cfg.log_level)

    room_store = InMemoryRoomStore()
    pubsub = InMemoryPubSubBus()
    save_store = FileSaveStore(cfg.saves_dir, cfg.json_path, cfg.md_path)
    room_service = RoomService(room_store, pubsub=pubsub, settings=cfg)
    scheduler = RoomScheduler(
        on_clock_timeout=room_service.check_timeout,
        on_rematch_expire=room_service.expire_rematch,
        on_reap_rooms=room_service.reap_expired_rooms,
        on_countdown_complete=room_service.complete_countdown,
        reaper_interval_sec=cfg.reaper_interval_sec,
    )
    room_service.attach_scheduler(scheduler)
    hub = RoomHub(room_service, pubsub=pubsub, settings=cfg)
    discovery = LanDiscoveryServer(cfg, room_store)

    app = web.Application(
        client_max_size=cfg.max_http_body_bytes,
        middlewares=[cors_and_error_middleware],
    )
    app["settings"] = cfg
    app["room_store"] = room_store
    app["pubsub"] = pubsub
    app["save_store"] = save_store
    app["room_service"] = room_service
    app["scheduler"] = scheduler
    app["hub"] = hub
    app["ws_hub"] = hub
    app["discovery"] = discovery

    register_http_routes(app)
    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/ws/rooms/{room_id}", ws_handler)

    async def on_startup(_app: web.Application) -> None:
        scheduler.start()
        await discovery.start()
        info = build_server_info(cfg, room_store)
        logging.getLogger("xiangqi.main").info(
            "Xiangqi WebSocket server listening on http://%s:%d (WS: /ws)",
            cfg.host,
            cfg.port,
        )
        for url in info["urls"]:
            logging.getLogger("xiangqi.main").info("LAN URL: %s", url)

    async def on_shutdown(_app: web.Application) -> None:
        logging.getLogger("xiangqi.main").info("Shutting down gracefully...")
        await hub.close_all()
        await scheduler.stop()
        discovery.stop()

    app.on_startup.append(on_startup)
    app.on_shutdown.append(on_shutdown)
    return app


def main() -> None:
    cfg = Settings.from_env()
    app = create_app(cfg)
    web.run_app(app, host=cfg.host, port=cfg.port, print=None)


if __name__ == "__main__":
    main()
