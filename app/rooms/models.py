"""Room state models with bounded chat history and incremental repetition tracking."""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, FrozenSet, List, Optional, Set, Tuple

from app.domain.xiangqi import (
    Board,
    IdentityBoard,
    board_key,
    clone_board,
    create_initial_board,
    create_initial_identities,
)


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def sanitize_player_name(name: Optional[str]) -> str:
    if not isinstance(name, str):
        return ""
    return name.strip()[:24]


@dataclass
class Room:
    room_id: str
    status: str
    host_side_config: Any
    host_side: str
    guest_side: str
    host_token: str
    guest_token: Optional[str]
    game_time_sec: int
    move_timeout_sec: int
    random_time: bool
    random_move_timeout: bool
    red_time_left: float
    black_time_left: float
    move_time_left: float
    last_tick: float
    turn: str
    board: Board
    identities: IdentityBoard
    position_occurrences: Dict[str, List[int]]
    moves: List[Dict[str, Any]]
    move_targets: List[FrozenSet[str]]
    chat: Deque[Dict[str, Any]]
    winner: Optional[str] = None
    end_reason: Optional[str] = None
    repetition_reason: Optional[str] = None
    draw_offer: Optional[str] = None
    countdown_ends_at_ms: Optional[int] = None
    game_id: int = 1
    rematch_offer: Optional[Dict[str, Any]] = None
    rematch_result: Optional[Dict[str, Any]] = None
    rematch_requests: Set[Tuple[str, str]] = field(default_factory=set)
    version: int = 1
    created_at: float = field(default_factory=time.time)
    last_activity_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    host_online: bool = False
    guest_online: bool = False
    host_name: str = ""
    guest_name: str = ""
    active_connections: int = 0
    lock: threading.RLock = field(default_factory=threading.RLock)

    def __getitem__(self, key: str) -> Any:
        if key == "lock":
            return self.lock
        if key == "rematchTimer":
            return None
        raise KeyError(key)

    def seat_for_token(self, token: Optional[str]) -> Optional[str]:
        if token and token == self.host_token:
            return "host"
        if token and token == self.guest_token:
            return "guest"
        return None

    def side_for_token(self, token: Optional[str]) -> Optional[str]:
        seat = self.seat_for_token(token)
        if seat == "host":
            return self.host_side
        if seat == "guest":
            return self.guest_side
        return None

    def name_for_side(self, side: str) -> Optional[str]:
        if side == self.host_side:
            return self.host_name or None
        if side == self.guest_side:
            return self.guest_name or None
        return None

    def matches_game(self, game_id: Optional[int]) -> bool:
        if game_id is None:
            return self.game_id == 1
        return type(game_id) is int and game_id == self.game_id

    def countdown_remaining_ms(self) -> int:
        if self.status != "countdown" or self.countdown_ends_at_ms is None:
            return 0
        return max(0, self.countdown_ends_at_ms - now_ms())

    def next_timeout_delay_sec(self) -> Optional[float]:
        if self.status != "playing":
            return None
        candidates: List[float] = []
        if self.game_time_sec > 0:
            active_left = self.red_time_left if self.turn == "r" else self.black_time_left
            candidates.append(max(0.0, active_left))
        if self.move_timeout_sec > 0:
            candidates.append(max(0.0, self.move_time_left))
        if not candidates:
            return None
        return min(candidates)

    def reset_for_new_game(self, swap_sides: bool, start_countdown_ms: int = 0) -> None:
        if swap_sides:
            self.host_side, self.guest_side = self.guest_side, self.host_side
        self.game_id += 1
        self.rematch_requests.clear()
        self.board = create_initial_board()
        self.identities = create_initial_identities(self.board)
        self.position_occurrences = {board_key(self.board, "r"): [0]}
        self.moves = []
        self.move_targets = []
        self.turn = "r"
        self.winner = None
        self.end_reason = None
        self.repetition_reason = None
        self.draw_offer = None
        self.red_time_left = float(self.game_time_sec)
        self.black_time_left = float(self.game_time_sec)
        self.move_time_left = float(self.move_timeout_sec)
        self.last_tick = time.time()
        self.finished_at = None
        if start_countdown_ms > 0:
            self.countdown_ends_at_ms = now_ms() + start_countdown_ms
            self.status = "countdown"
        else:
            self.countdown_ends_at_ms = None
            self.status = "playing"

    def serialize(self) -> Dict[str, Any]:
        return {
            "roomId": self.room_id,
            "status": self.status,
            "hostSideConfig": self.host_side_config,
            "hostSide": self.host_side,
            "guestSide": self.guest_side,
            "hostName": self.host_name or None,
            "guestName": self.guest_name or None,
            "redName": self.name_for_side("r"),
            "blackName": self.name_for_side("b"),
            "playersJoined": (1 if self.host_token else 0) + (1 if self.guest_token else 0),
            "gameTimeSec": self.game_time_sec,
            "moveTimeoutSec": self.move_timeout_sec,
            "randomTime": self.random_time,
            "randomMoveTimeout": self.random_move_timeout,
            "redTimeLeft": round(self.red_time_left, 1),
            "blackTimeLeft": round(self.black_time_left, 1),
            "moveTimeLeft": round(self.move_time_left, 1),
            "redTimeLeftMs": max(0, int(round(self.red_time_left * 1000))),
            "blackTimeLeftMs": max(0, int(round(self.black_time_left * 1000))),
            "moveTimeLeftMs": max(0, int(round(self.move_time_left * 1000))),
            "turn": self.turn,
            "board": clone_board(self.board),
            "moves": list(self.moves),
            "chat": list(self.chat),
            "winner": self.winner,
            "endReason": self.end_reason,
            "repetitionReason": self.repetition_reason,
            "drawOffer": self.draw_offer,
            "gameId": self.game_id,
            "rematchOffer": self.rematch_offer,
            "rematchResult": self.rematch_result,
            "presence": {
                "hostOnline": self.host_online,
                "guestOnline": self.guest_online,
            },
            "version": self.version,
            "countdownEndsAtMs": self.countdown_ends_at_ms,
            "countdownRemainingMs": self.countdown_remaining_ms(),
            "serverNowMs": now_ms(),
        }

    def serialize_summary(self) -> Dict[str, Any]:
        return {
            "roomId": self.room_id,
            "status": self.status,
            "hostSide": self.host_side,
            "guestSide": self.guest_side,
            "hostName": self.host_name or None,
            "guestName": self.guest_name or None,
            "redName": self.name_for_side("r"),
            "blackName": self.name_for_side("b"),
            "playersJoined": (1 if self.host_token else 0) + (1 if self.guest_token else 0),
            "gameTimeSec": self.game_time_sec,
            "moveTimeoutSec": self.move_timeout_sec,
            "gameId": self.game_id,
            "turn": self.turn,
            "presence": {
                "hostOnline": self.host_online,
                "guestOnline": self.guest_online,
            },
            "version": self.version,
            "countdownEndsAtMs": self.countdown_ends_at_ms,
            "countdownRemainingMs": self.countdown_remaining_ms(),
            "serverNowMs": now_ms(),
        }


def make_chat_deque(maxlen: int = 80) -> Deque[Dict[str, Any]]:
    return deque(maxlen=maxlen)
