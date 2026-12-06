"""WebSocket message parsing, validation, and envelope builders."""

from __future__ import annotations

import json
from typing import Any, Dict, Optional, Tuple

from app.rooms.models import now_ms


class ProtocolError(Exception):
    def __init__(self, code: str, message: str, request_id: Optional[str] = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.request_id = request_id


def parse_ws_message(raw_text: str) -> Tuple[str, Optional[str], Dict[str, Any]]:
    try:
        data = json.loads(raw_text)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ProtocolError("BAD_REQUEST", f"Invalid JSON: {exc}") from exc

    if not isinstance(data, dict):
        raise ProtocolError("BAD_REQUEST", "Message must be a JSON object.")

    msg_type = data.get("type")
    if not isinstance(msg_type, str) or not msg_type:
        raise ProtocolError("BAD_REQUEST", "Missing or invalid 'type' field.")

    request_id = data.get("requestId")
    if request_id is not None and not isinstance(request_id, str):
        raise ProtocolError("BAD_REQUEST", "'requestId' must be a string.")

    return msg_type, request_id, data


def make_ack(request_id: str, **extra: Any) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "type": "ack",
        "requestId": request_id,
        "ok": True,
        "serverNowMs": now_ms(),
    }
    payload.update(extra)
    return payload


def make_error(code: str, message: str, request_id: Optional[str] = None) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "type": "error",
        "code": code,
        "message": message,
        "serverNowMs": now_ms(),
    }
    if request_id is not None:
        payload["requestId"] = request_id
    return payload


def make_pong(client_now_ms: Any = None) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "type": "pong",
        "serverNowMs": now_ms(),
    }
    if client_now_ms is not None:
        payload["clientNowMs"] = client_now_ms
    return payload
