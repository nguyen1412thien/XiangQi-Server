"""Centralized configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass

_SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_ROOT_DIR = os.path.dirname(_SERVER_DIR)
_DEFAULT_WEB_DIR = os.path.join(_ROOT_DIR, "web")
_DEFAULT_DATA_DIR = os.path.join(_ROOT_DIR, "data")


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    port: int = 8000
    host: str = "0.0.0.0"
    discovery_port: int = 8001
    enable_discovery: bool = True

    web_dir: str = _DEFAULT_WEB_DIR
    data_dir: str = _DEFAULT_DATA_DIR
    json_path: str = os.path.join(_DEFAULT_DATA_DIR, "current-game.json")
    md_path: str = os.path.join(_DEFAULT_DATA_DIR, "current-game.md")
    saves_dir: str = os.path.join(_DEFAULT_DATA_DIR, "saved_games")

    # Resource & security limits
    max_rooms: int = 500
    max_connections_per_room: int = 20
    max_ws_msg_bytes: int = 65_536
    max_http_body_bytes: int = 1_048_576
    chat_history_limit: int = 80

    # WebSocket heartbeat & presence
    ws_heartbeat_sec: float = 20.0
    ws_pong_timeout_sec: float = 10.0

    # Room TTLs & reaper
    start_countdown_ms: int = 5_000
    rematch_ttl_ms: int = 30_000
    room_waiting_ttl_sec: float = 1800.0
    room_finished_ttl_sec: float = 1800.0
    room_idle_ttl_sec: float = 3600.0
    reaper_interval_sec: float = 60.0

    # CORS & logging
    cors_allow_origins: str = "*"
    log_level: str = "INFO"

    @classmethod
    def from_env(cls) -> "Settings":
        data_dir = os.environ.get("DATA_DIR") or _DEFAULT_DATA_DIR
        web_dir = os.environ.get("WEB_DIR") or _DEFAULT_WEB_DIR
        saves_dir = os.environ.get("SAVES_DIR") or os.path.join(data_dir, "saved_games")
        return cls(
            port=_env_int("PORT", 8000, 1),
            host=os.environ.get("HOST", "0.0.0.0"),
            discovery_port=_env_int("DISCOVERY_PORT", 8001, 1),
            enable_discovery=_env_bool("ENABLE_DISCOVERY", True),
            web_dir=web_dir,
            data_dir=data_dir,
            json_path=os.path.join(data_dir, "current-game.json"),
            md_path=os.path.join(data_dir, "current-game.md"),
            saves_dir=saves_dir,
            max_rooms=_env_int("MAX_ROOMS", 500, 1),
            max_connections_per_room=_env_int("MAX_CONNECTIONS_PER_ROOM", 20, 2),
            max_ws_msg_bytes=_env_int("MAX_WS_MSG_BYTES", 65_536, 1024),
            max_http_body_bytes=_env_int("MAX_HTTP_BODY_BYTES", 1_048_576, 1024),
            chat_history_limit=_env_int("CHAT_HISTORY_LIMIT", 80, 10),
            ws_heartbeat_sec=float(_env_int("WS_HEARTBEAT_SEC", 20, 5)),
            ws_pong_timeout_sec=float(_env_int("WS_PONG_TIMEOUT_SEC", 10, 2)),
            start_countdown_ms=_env_int("START_COUNTDOWN_MS", 5_000, 0),
            rematch_ttl_ms=_env_int("REMATCH_TTL_MS", 30_000, 1000),
            room_waiting_ttl_sec=float(_env_int("ROOM_WAITING_TTL_SEC", 1800, 1)),
            room_finished_ttl_sec=float(_env_int("ROOM_FINISHED_TTL_SEC", 1800, 1)),
            room_idle_ttl_sec=float(_env_int("ROOM_IDLE_TTL_SEC", 3600, 1)),
            reaper_interval_sec=float(_env_int("REAPER_INTERVAL_SEC", 60, 1)),
            cors_allow_origins=os.environ.get("CORS_ALLOW_ORIGINS", "*"),
            log_level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        )
