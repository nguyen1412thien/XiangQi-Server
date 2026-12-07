"""RoomService: authoritative PvP game logic, clocks, rematch idempotency, and lifecycle."""

from __future__ import annotations

import random
import secrets
import string
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from app.config import Settings
from app.domain.xiangqi import (
    board_key,
    compute_attacked_target_ids,
    create_initial_board,
    create_initial_identities,
    evaluate_repetition_cycle,
    has_any_legal_move,
    is_in_check,
    is_legal_move,
    to_notation,
)
from app.rooms.models import Room, make_chat_deque, now_ms, sanitize_player_name
from app.rooms.scheduler import RoomScheduler
from app.storage.interfaces import PubSubBus, RoomStore


@dataclass
class ServiceResult:
    ok: bool
    room: Optional[Dict[str, Any]] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    extra: Dict[str, Any] = field(default_factory=dict)
    events: List[Dict[str, Any]] = field(default_factory=list)


class RoomService:
    def __init__(
        self,
        store: RoomStore,
        pubsub: Optional[PubSubBus] = None,
        settings: Optional[Settings] = None,
        scheduler: Optional[RoomScheduler] = None,
    ) -> None:
        self.store = store
        self.pubsub = pubsub
        self.settings = settings or Settings.from_env()
        self.scheduler = scheduler

    def attach_scheduler(self, scheduler: RoomScheduler) -> None:
        self.scheduler = scheduler

    def _gen_room_id(self) -> str:
        alphabet = string.ascii_uppercase + string.digits
        for _ in range(1000):
            rid = "".join(random.choice(alphabet) for _ in range(6))
            if not self.store.exists(rid):
                return rid
        raise RuntimeError("Unable to allocate unique room ID.")

    def _schedule_clock(self, room: Room) -> None:
        if self.scheduler is None:
            return
        delay = room.next_timeout_delay_sec()
        if delay is not None:
            self.scheduler.schedule_clock_timeout(room.room_id, delay)

    def _schedule_rematch(self, room: Room, offer: Dict[str, Any]) -> None:
        if self.scheduler is None:
            return
        delay = max(0, offer["expiresAtMs"] - now_ms()) / 1000.0
        self.scheduler.schedule_rematch_expire(room.room_id, delay)

    def _schedule_countdown(self, room: Room) -> None:
        if self.scheduler is None or room.countdown_ends_at_ms is None:
            return
        delay = max(0, room.countdown_ends_at_ms - now_ms()) / 1000.0
        self.scheduler.schedule_countdown_complete(room.room_id, delay)

    def _complete_countdown_locked(self, room: Room) -> Optional[Dict[str, Any]]:
        if room.status == "countdown" and room.countdown_ends_at_ms is not None and now_ms() >= room.countdown_ends_at_ms:
            room.status = "playing"
            room.countdown_ends_at_ms = None
            room.last_tick = time.time()
            room.version += 1
            self._schedule_clock(room)
            return {"type": "room.snapshot", **room.serialize()}
        return None

    def _build_ended_event(self, room: Room) -> Dict[str, Any]:
        return {
            "type": "game.ended",
            "roomId": room.room_id,
            "gameId": room.game_id,
            "version": room.version,
            "serverNowMs": now_ms(),
            "winner": room.winner,
            "endReason": room.end_reason,
            "repetitionReason": room.repetition_reason,
            "redTimeLeftMs": max(0, int(round(room.red_time_left * 1000))),
            "blackTimeLeftMs": max(0, int(round(room.black_time_left * 1000))),
            "moveTimeLeftMs": max(0, int(round(room.move_time_left * 1000))),
        }

    def _tick_clocks_locked(self, room: Room) -> Optional[Dict[str, Any]]:
        if room.status != "playing":
            return None
        now = time.time()
        elapsed = max(0.0, now - room.last_tick)
        room.last_tick = now
        turn = room.turn

        if room.game_time_sec > 0:
            if turn == "r":
                room.red_time_left = max(0.0, room.red_time_left - elapsed)
                if room.red_time_left <= 0:
                    room.status = "finished"
                    room.winner = "b"
                    room.end_reason = "timeout_game"
                    room.finished_at = now
                    room.version += 1
                    return self._build_ended_event(room)
            else:
                room.black_time_left = max(0.0, room.black_time_left - elapsed)
                if room.black_time_left <= 0:
                    room.status = "finished"
                    room.winner = "r"
                    room.end_reason = "timeout_game"
                    room.finished_at = now
                    room.version += 1
                    return self._build_ended_event(room)

        if room.move_timeout_sec > 0:
            room.move_time_left = max(0.0, room.move_time_left - elapsed)
            if room.move_time_left <= 0:
                room.status = "finished"
                room.winner = "b" if turn == "r" else "r"
                room.end_reason = "timeout_move"
                room.finished_at = now
                room.version += 1
                return self._build_ended_event(room)

        return None

    def _finish_rematch_locked(self, room: Room, status: str) -> None:
        if room.rematch_offer is None:
            return
        room.rematch_result = {**room.rematch_offer, "status": status}
        room.rematch_offer = None

    def _expire_rematch_locked(self, room: Room) -> Optional[Dict[str, Any]]:
        offer = room.rematch_offer
        if offer and now_ms() >= offer["expiresAtMs"]:
            self._finish_rematch_locked(room, "expired")
            room.version += 1
            return {
                "type": "game.rematch_updated",
                "roomId": room.room_id,
                "gameId": room.game_id,
                "version": room.version,
                "serverNowMs": now_ms(),
                "rematchOffer": room.rematch_offer,
                "rematchResult": room.rematch_result,
            }
        return None

    def create_room(
        self,
        host_side: str = "r",
        game_time_sec: Any = 600,
        move_timeout_sec: Any = 60,
        player_name: Optional[str] = None,
    ) -> ServiceResult:
        if self.store.count() >= self.settings.max_rooms:
            return ServiceResult(
                ok=False,
                error_code="ROOM_LIMIT_REACHED",
                error_message="Máy chủ đã đạt giới hạn số phòng tối đa.",
            )

        rid = self._gen_room_id()
        random_time = game_time_sec == "random"
        resolved_game_time = random.choice([300, 600, 900]) if random_time else max(0, int(game_time_sec or 0))

        random_move = move_timeout_sec == "random"
        resolved_move_timeout = random.choice([30, 60]) if random_move else max(0, int(move_timeout_sec or 0))

        if host_side == "random":
            resolved_host_side = random.choice(["r", "b"])
        elif host_side in ("r", "b"):
            resolved_host_side = host_side
        else:
            resolved_host_side = "r"

        guest_side = "b" if resolved_host_side == "r" else "r"
        host_token = secrets.token_hex(16)
        board = create_initial_board()
        now = time.time()

        room = Room(
            room_id=rid,
            status="waiting",
            host_side_config=host_side,
            host_side=resolved_host_side,
            guest_side=guest_side,
            host_token=host_token,
            guest_token=None,
            game_time_sec=resolved_game_time,
            move_timeout_sec=resolved_move_timeout,
            random_time=random_time,
            random_move_timeout=random_move,
            red_time_left=float(resolved_game_time),
            black_time_left=float(resolved_game_time),
            move_time_left=float(resolved_move_timeout),
            last_tick=now,
            turn="r",
            board=board,
            identities=create_initial_identities(board),
            position_occurrences={board_key(board, "r"): [0]},
            moves=[],
            move_targets=[],
            chat=make_chat_deque(self.settings.chat_history_limit),
            host_name=sanitize_player_name(player_name),
            created_at=now,
            last_activity_at=now,
        )
        self.store.put(room)
        return ServiceResult(
            ok=True,
            room=room.serialize(),
            extra={
                "roomId": rid,
                "playerToken": host_token,
                "side": resolved_host_side,
                "role": "host",
            },
        )

    def get_room_state(self, room_id: str, summary_only: bool = False) -> Optional[Dict[str, Any]]:
        room = self.store.get(room_id)
        if not room:
            return None
        with room.lock:
            self._expire_rematch_locked(room)
            self._complete_countdown_locked(room)
            self._tick_clocks_locked(room)
            return room.serialize_summary() if summary_only else room.serialize()

    def join_room(
        self,
        room_id: str,
        player_token: Optional[str] = None,
        as_spectator: bool = False,
        player_name: Optional[str] = None,
    ) -> ServiceResult:
        room = self.store.get(room_id)
        if not room:
            return ServiceResult(ok=False, error_code="ROOM_NOT_FOUND", error_message="Không tìm thấy phòng.")

        clean_name = sanitize_player_name(player_name)

        with room.lock:
            events: List[Dict[str, Any]] = []
            rematch_ev = self._expire_rematch_locked(room)
            if rematch_ev:
                events.append(rematch_ev)
            countdown_ev = self._complete_countdown_locked(room)
            if countdown_ev:
                events.append(countdown_ev)
            timeout_ev = self._tick_clocks_locked(room)
            if timeout_ev:
                events.append(timeout_ev)

            room.last_activity_at = time.time()

            if player_token and player_token == room.host_token:
                if clean_name:
                    room.host_name = clean_name
                return ServiceResult(
                    ok=True,
                    room=room.serialize(),
                    extra={
                        "roomId": room.room_id,
                        "playerToken": player_token,
                        "side": room.host_side,
                        "role": "host",
                    },
                    events=events,
                )
            if player_token and player_token == room.guest_token:
                if clean_name:
                    room.guest_name = clean_name
                return ServiceResult(
                    ok=True,
                    room=room.serialize(),
                    extra={
                        "roomId": room.room_id,
                        "playerToken": player_token,
                        "side": room.guest_side,
                        "role": "guest",
                    },
                    events=events,
                )
            if as_spectator:
                return ServiceResult(
                    ok=True,
                    room=room.serialize(),
                    extra={
                        "roomId": room.room_id,
                        "playerToken": None,
                        "side": None,
                        "role": "spectator",
                    },
                    events=events,
                )
            if room.guest_token is not None:
                return ServiceResult(
                    ok=False,
                    error_code="ROOM_FULL",
                    error_message="Phòng đã đủ 2 người chơi.",
                    events=events,
                )

            guest_token = secrets.token_hex(16)
            if room.rematch_offer:
                self._finish_rematch_locked(room, "cancelled")
            room.rematch_result = None
            room.rematch_requests.clear()
            room.guest_token = guest_token
            room.guest_name = clean_name
            started_playing = False
            started_countdown = False
            if room.status == "waiting":
                if self.settings.start_countdown_ms > 0:
                    room.status = "countdown"
                    room.countdown_ends_at_ms = now_ms() + self.settings.start_countdown_ms
                    room.last_tick = time.time()
                    started_countdown = True
                    countdown_sec = max(1, int(round(self.settings.start_countdown_ms / 1000)))
                    sys_msg = {
                        "id": secrets.token_hex(6),
                        "side": "sys",
                        "text": f"Đối phương đã vào phòng. Trận đấu bắt đầu sau {countdown_sec} giây!",
                        "ts": time.strftime("%H:%M"),
                    }
                    room.chat.append(sys_msg)
                else:
                    room.status = "playing"
                    room.last_tick = time.time()
                    started_playing = True
                    sys_msg = {
                        "id": secrets.token_hex(6),
                        "side": "sys",
                        "text": "Đối phương đã vào phòng. Trận đấu bắt đầu!",
                        "ts": time.strftime("%H:%M"),
                    }
                    room.chat.append(sys_msg)

            room.version += 1
            snapshot = room.serialize()
            if started_countdown:
                self._schedule_countdown(room)
                events.append({"type": "room.snapshot", **snapshot})
            elif started_playing:
                self._schedule_clock(room)
                events.append({"type": "room.snapshot", **snapshot})

            return ServiceResult(
                ok=True,
                room=snapshot,
                extra={
                    "roomId": room.room_id,
                    "playerToken": guest_token,
                    "side": room.guest_side,
                    "role": "guest",
                },
                events=events,
            )

    def make_move(
        self,
        room_id: str,
        player_token: Optional[str],
        move: Dict[str, Any],
        game_id: Optional[int] = None,
    ) -> ServiceResult:
        room = self.store.get(room_id)
        if not room:
            return ServiceResult(ok=False, error_code="ROOM_NOT_FOUND", error_message="Không tìm thấy phòng.")

        with room.lock:
            events: List[Dict[str, Any]] = []
            rematch_ev = self._expire_rematch_locked(room)
            if rematch_ev:
                events.append(rematch_ev)

            if not room.matches_game(game_id):
                return ServiceResult(
                    ok=False,
                    error_code="WRONG_GAME_ID",
                    error_message="Lệnh thuộc ván cờ khác.",
                    events=events,
                )

            countdown_ev = self._complete_countdown_locked(room)
            if countdown_ev:
                events.append(countdown_ev)

            timeout_ev = self._tick_clocks_locked(room)
            if timeout_ev:
                events.append(timeout_ev)
                return ServiceResult(
                    ok=False,
                    error_code="GAME_NOT_PLAYING",
                    error_message="Ván đấu chưa bắt đầu hoặc đã kết thúc.",
                    events=events,
                )

            if room.status != "playing":
                return ServiceResult(
                    ok=False,
                    error_code="GAME_NOT_PLAYING",
                    error_message="Ván đấu chưa bắt đầu hoặc đã kết thúc.",
                    events=events,
                )

            side = room.side_for_token(player_token)
            if not side:
                return ServiceResult(
                    ok=False,
                    error_code="UNAUTHORIZED",
                    error_message="Không có quyền trong phòng này.",
                    events=events,
                )
            if side != room.turn:
                return ServiceResult(
                    ok=False,
                    error_code="NOT_YOUR_TURN",
                    error_message="Chưa tới lượt của bạn.",
                    events=events,
                )

            try:
                fr, fc = int(move["fromR"]), int(move["fromC"])
                tr, tc = int(move["toR"]), int(move["toC"])
            except (KeyError, TypeError, ValueError):
                return ServiceResult(
                    ok=False,
                    error_code="BAD_REQUEST",
                    error_message="Tọa độ nước đi không hợp lệ.",
                    events=events,
                )

            if not is_legal_move(room.board, side, fr, fc, tr, tc):
                return ServiceResult(
                    ok=False,
                    error_code="ILLEGAL_MOVE",
                    error_message="Nước đi không hợp lệ.",
                    events=events,
                )

            room.last_activity_at = time.time()
            room.draw_offer = None
            captured = room.board[tr][tc]
            notation = to_notation(room.board, fr, fc, tr, tc)

            # Apply move in-place on room.board and room.identities
            room.board[tr][tc] = room.board[fr][fc]
            room.board[fr][fc] = None
            room.identities[tr][tc] = room.identities[fr][fc]
            room.identities[fr][fc] = None

            opp = "b" if side == "r" else "r"
            in_check = is_in_check(room.board, opp)
            attacked_targets = compute_attacked_target_ids(room.board, room.identities, side)

            move_record = {
                "side": side,
                "move": {"fromR": fr, "fromC": fc, "toR": tr, "toC": tc},
                "notation": notation,
                "captured": captured,
                "inCheck": in_check,
            }
            room.moves.append(move_record)
            room.move_targets.append(attacked_targets)

            room.turn = opp
            key = board_key(room.board, opp)
            occ = room.position_occurrences.setdefault(key, [])
            occ.append(len(room.moves))

            ended = False
            if not has_any_legal_move(room.board, opp):
                room.status = "finished"
                room.winner = side
                room.end_reason = "checkmate" if in_check else "stalemate"
                room.finished_at = room.last_activity_at
                ended = True
            else:
                repetition = evaluate_repetition_cycle(room.moves, occ, room.move_targets)
                if repetition:
                    room.status = "finished"
                    room.winner, repetition_reason = repetition
                    room.end_reason = "draw_repetition" if room.winner is None else "perpetual"
                    room.repetition_reason = repetition_reason
                    room.finished_at = room.last_activity_at
                    ended = True
                else:
                    room.move_time_left = float(room.move_timeout_sec)
                    room.last_tick = time.time()
                    self._schedule_clock(room)

            room.version += 1
            now_epoch = now_ms()
            events.append({
                "type": "game.moved",
                "roomId": room.room_id,
                "gameId": room.game_id,
                "version": room.version,
                "serverNowMs": now_epoch,
                "move": move_record["move"],
                "side": side,
                "notation": notation,
                "captured": captured,
                "inCheck": in_check,
                "turn": room.turn,
                "redTimeLeftMs": max(0, int(round(room.red_time_left * 1000))),
                "blackTimeLeftMs": max(0, int(round(room.black_time_left * 1000))),
                "moveTimeLeftMs": max(0, int(round(room.move_time_left * 1000))),
                "drawOffer": None,
            })
            if ended:
                events.append(self._build_ended_event(room))

            return ServiceResult(ok=True, room=room.serialize(), events=events)

    def add_chat(self, room_id: str, player_token: Optional[str], text: str) -> ServiceResult:
        room = self.store.get(room_id)
        if not room:
            return ServiceResult(ok=False, error_code="ROOM_NOT_FOUND", error_message="Không tìm thấy phòng.")

        clean = (text or "").strip()
        if not clean:
            return ServiceResult(ok=False, error_code="BAD_REQUEST", error_message="Tin nhắn trống.")

        with room.lock:
            events: List[Dict[str, Any]] = []
            rematch_ev = self._expire_rematch_locked(room)
            if rematch_ev:
                events.append(rematch_ev)

            seat = room.seat_for_token(player_token)
            if not seat:
                return ServiceResult(
                    ok=False,
                    error_code="UNAUTHORIZED",
                    error_message="Không có quyền gửi tin nhắn trong phòng này.",
                    events=events,
                )

            room.last_activity_at = time.time()
            msg = {
                "id": secrets.token_hex(6),
                "side": room.host_side if seat == "host" else room.guest_side,
                "fromSeat": seat,
                "senderName": (room.host_name if seat == "host" else room.guest_name) or None,
                "text": clean[:400],
                "ts": time.strftime("%H:%M"),
            }
            room.chat.append(msg)
            room.version += 1
            events.append({
                "type": "chat.message",
                "roomId": room.room_id,
                "version": room.version,
                "serverNowMs": now_ms(),
                "message": msg,
            })
            return ServiceResult(ok=True, room=room.serialize(), events=events)

    def resign(
        self,
        room_id: str,
        player_token: Optional[str],
        game_id: Optional[int] = None,
    ) -> ServiceResult:
        room = self.store.get(room_id)
        if not room:
            return ServiceResult(ok=False, error_code="ROOM_NOT_FOUND", error_message="Không tìm thấy phòng.")

        with room.lock:
            events: List[Dict[str, Any]] = []
            rematch_ev = self._expire_rematch_locked(room)
            if rematch_ev:
                events.append(rematch_ev)

            if not room.matches_game(game_id):
                return ServiceResult(
                    ok=False,
                    error_code="WRONG_GAME_ID",
                    error_message="Lệnh thuộc ván cờ khác.",
                    events=events,
                )

            countdown_ev = self._complete_countdown_locked(room)
            if countdown_ev:
                events.append(countdown_ev)

            timeout_ev = self._tick_clocks_locked(room)
            if timeout_ev:
                events.append(timeout_ev)
                return ServiceResult(
                    ok=False,
                    error_code="GAME_NOT_PLAYING",
                    error_message="Không thể đầu hàng lúc này.",
                    events=events,
                )

            side = room.side_for_token(player_token)
            if not side or room.status != "playing":
                return ServiceResult(
                    ok=False,
                    error_code="GAME_NOT_PLAYING" if side else "UNAUTHORIZED",
                    error_message="Không thể đầu hàng lúc này.",
                    events=events,
                )

            room.last_activity_at = time.time()
            room.status = "finished"
            room.winner = "b" if side == "r" else "r"
            room.end_reason = "resign"
            room.finished_at = room.last_activity_at
            room.version += 1
            events.append(self._build_ended_event(room))
            return ServiceResult(ok=True, room=room.serialize(), events=events)

    def offer_draw(
        self,
        room_id: str,
        player_token: Optional[str],
        accept: bool = False,
        decline: bool = False,
        game_id: Optional[int] = None,
    ) -> ServiceResult:
        room = self.store.get(room_id)
        if not room:
            return ServiceResult(ok=False, error_code="ROOM_NOT_FOUND", error_message="Không tìm thấy phòng.")

        with room.lock:
            events: List[Dict[str, Any]] = []
            rematch_ev = self._expire_rematch_locked(room)
            if rematch_ev:
                events.append(rematch_ev)

            if not room.matches_game(game_id):
                return ServiceResult(
                    ok=False,
                    error_code="WRONG_GAME_ID",
                    error_message="Lệnh thuộc ván cờ khác.",
                    events=events,
                )

            side = room.side_for_token(player_token)
            if not side:
                return ServiceResult(
                    ok=False,
                    error_code="UNAUTHORIZED",
                    error_message="Không có quyền trong phòng này.",
                    events=events,
                )

            countdown_ev = self._complete_countdown_locked(room)
            if countdown_ev:
                events.append(countdown_ev)

            timeout_ev = self._tick_clocks_locked(room)
            if timeout_ev:
                events.append(timeout_ev)
                return ServiceResult(
                    ok=False,
                    error_code="GAME_NOT_PLAYING",
                    error_message="Ván đấu đang không diễn ra.",
                    events=events,
                )

            if room.status != "playing":
                return ServiceResult(
                    ok=False,
                    error_code="GAME_NOT_PLAYING",
                    error_message="Ván đấu đang không diễn ra.",
                    events=events,
                )

            room.last_activity_at = time.time()
            opponent = "b" if side == "r" else "r"
            ended = False
            if accept or decline:
                if room.draw_offer != opponent:
                    return ServiceResult(
                        ok=False,
                        error_code="DRAW_EXPIRED",
                        error_message="Lời mời hòa đã hết hiệu lực.",
                        events=events,
                    )
                room.draw_offer = None
                if accept:
                    room.status = "finished"
                    room.winner = None
                    room.end_reason = "draw"
                    room.finished_at = room.last_activity_at
                    ended = True
            elif room.draw_offer is None:
                room.draw_offer = side
            else:
                return ServiceResult(
                    ok=False,
                    error_code="DRAW_ALREADY_OFFERED",
                    error_message="Đã có lời mời hòa.",
                    events=events,
                )

            room.version += 1
            events.append({
                "type": "game.draw_updated",
                "roomId": room.room_id,
                "gameId": room.game_id,
                "version": room.version,
                "serverNowMs": now_ms(),
                "drawOffer": room.draw_offer,
            })
            if ended:
                events.append(self._build_ended_event(room))
            return ServiceResult(ok=True, room=room.serialize(), events=events)

    def rematch(
        self,
        room_id: str,
        player_token: Optional[str],
        action: Optional[str] = None,
        swap_sides: Optional[bool] = None,
        game_id: Optional[int] = None,
        offer_id: Optional[str] = None,
        request_id: Optional[str] = None,
    ) -> ServiceResult:
        room = self.store.get(room_id)
        if not room:
            return ServiceResult(ok=False, error_code="ROOM_NOT_FOUND", error_message="Không tìm thấy phòng.")

        with room.lock:
            if action not in ("offer", "accept", "decline", "cancel"):
                return ServiceResult(
                    ok=False,
                    error_code="BAD_REQUEST",
                    error_message="Thao tác đánh lại không hợp lệ.",
                )

            events: List[Dict[str, Any]] = []
            rematch_ev = self._expire_rematch_locked(room)
            if rematch_ev:
                events.append(rematch_ev)

            seat = room.seat_for_token(player_token)
            if not seat:
                return ServiceResult(
                    ok=False,
                    error_code="UNAUTHORIZED",
                    error_message="Không có quyền trong phòng này.",
                    events=events,
                )

            room.last_activity_at = time.time()
            offer = room.rematch_offer

            if action == "offer":
                if type(game_id) is not int or type(swap_sides) is not bool:
                    return ServiceResult(
                        ok=False,
                        error_code="BAD_REQUEST",
                        error_message="Cần gameId và swapSides hợp lệ.",
                        events=events,
                    )
                if request_id is not None and (not isinstance(request_id, str) or not 1 <= len(request_id) <= 128):
                    return ServiceResult(
                        ok=False,
                        error_code="BAD_REQUEST",
                        error_message="requestId không hợp lệ.",
                        events=events,
                    )
                if game_id != room.game_id or room.status != "finished" or not room.guest_token:
                    return ServiceResult(
                        ok=False,
                        error_code="REMATCH_NOT_ALLOWED",
                        error_message="Chỉ có thể mời đánh lại sau khi ván kết thúc và phòng đủ hai người.",
                        events=events,
                    )
                request_key = (seat, request_id)
                if request_id is not None and request_key in room.rematch_requests:
                    return ServiceResult(ok=True, room=room.serialize(), events=events)
                if offer:
                    return ServiceResult(
                        ok=False,
                        error_code="REMATCH_ALREADY_PENDING",
                        error_message="Đã có lời mời đánh lại đang chờ.",
                        events=events,
                    )
                offer = {
                    "id": secrets.token_hex(16),
                    "gameId": game_id,
                    "fromSeat": seat,
                    "swapSides": swap_sides,
                    "expiresAtMs": now_ms() + self.settings.rematch_ttl_ms,
                }
                room.rematch_offer = offer
                room.rematch_result = None
                if request_id is not None:
                    room.rematch_requests.add(request_key)
                self._schedule_rematch(room, offer)
                new_game_payload = None
            else:
                if not offer or offer["id"] != offer_id:
                    return ServiceResult(
                        ok=False,
                        error_code="REMATCH_EXPIRED",
                        error_message="Lời mời đánh lại đã hết hiệu lực.",
                        events=events,
                    )
                if (seat == offer["fromSeat"]) != (action == "cancel"):
                    return ServiceResult(
                        ok=False,
                        error_code="UNAUTHORIZED",
                        error_message="Bạn không có quyền thực hiện thao tác này.",
                        events=events,
                    )
                outcome = {"accept": "accepted", "decline": "declined", "cancel": "cancelled"}[action]
                self._finish_rematch_locked(room, outcome)
                new_game_payload = None
                if action == "accept":
                    room.reset_for_new_game(offer["swapSides"], self.settings.start_countdown_ms)
                    if room.status == "countdown":
                        self._schedule_countdown(room)
                    else:
                        self._schedule_clock(room)
                    new_game_payload = {
                        "gameId": room.game_id,
                        "status": room.status,
                        "countdownEndsAtMs": room.countdown_ends_at_ms,
                        "countdownRemainingMs": room.countdown_remaining_ms(),
                        "hostSide": room.host_side,
                        "guestSide": room.guest_side,
                        "turn": room.turn,
                        "board": room.serialize()["board"],
                        "redTimeLeftMs": max(0, int(round(room.red_time_left * 1000))),
                        "blackTimeLeftMs": max(0, int(round(room.black_time_left * 1000))),
                        "moveTimeLeftMs": max(0, int(round(room.move_time_left * 1000))),
                    }

            room.version += 1
            rematch_event: Dict[str, Any] = {
                "type": "game.rematch_updated",
                "roomId": room.room_id,
                "gameId": room.game_id,
                "version": room.version,
                "serverNowMs": now_ms(),
                "rematchOffer": room.rematch_offer,
                "rematchResult": room.rematch_result,
            }
            if new_game_payload is not None:
                rematch_event["newGame"] = new_game_payload
            events.append(rematch_event)
            return ServiceResult(ok=True, room=room.serialize(), events=events)

    def set_presence(
        self,
        room_id: str,
        seat: Optional[str],
        online: bool,
        conn_delta: int = 0,
    ) -> Optional[Dict[str, Any]]:
        room = self.store.get(room_id)
        if not room:
            return None
        with room.lock:
            room.active_connections = max(0, room.active_connections + conn_delta)
            room.last_activity_at = time.time()
            changed = False
            if seat == "host" and room.host_online != online:
                room.host_online = online
                changed = True
            elif seat == "guest" and room.guest_online != online:
                room.guest_online = online
                changed = True
            if not changed:
                return None
            room.version += 1
            return {
                "type": "player.presence",
                "roomId": room.room_id,
                "version": room.version,
                "serverNowMs": now_ms(),
                "seat": seat,
                "online": online,
                "playersJoined": (1 if room.host_token else 0) + (1 if room.guest_token else 0),
            }

    async def check_timeout(self, room_id: str) -> None:
        room = self.store.get(room_id)
        if not room:
            return
        with room.lock:
            event = self._tick_clocks_locked(room)
        if event and self.pubsub is not None:
            await self.pubsub.publish(room_id, event)

    async def expire_rematch(self, room_id: str) -> None:
        room = self.store.get(room_id)
        if not room:
            return
        with room.lock:
            event = self._expire_rematch_locked(room)
        if event and self.pubsub is not None:
            await self.pubsub.publish(room_id, event)

    async def complete_countdown(self, room_id: str) -> None:
        room = self.store.get(room_id)
        if not room:
            return
        with room.lock:
            event = self._complete_countdown_locked(room)
        if event and self.pubsub is not None:
            await self.pubsub.publish(room_id, event)

    async def reap_expired_rooms(self) -> int:
        now = time.time()
        to_delete: List[str] = []
        for room in self.store.all_rooms():
            with room.lock:
                if room.active_connections > 0:
                    # Only reap rooms with active connections if completely idle beyond hard idle TTL
                    if (now - room.last_activity_at) > self.settings.room_idle_ttl_sec:
                        to_delete.append(room.room_id)
                    continue
                if room.status == "waiting" and (now - room.last_activity_at) > self.settings.room_waiting_ttl_sec:
                    to_delete.append(room.room_id)
                elif room.status == "finished":
                    ref = room.finished_at or room.last_activity_at
                    if (now - ref) > self.settings.room_finished_ttl_sec:
                        to_delete.append(room.room_id)
                elif (now - room.last_activity_at) > self.settings.room_idle_ttl_sec:
                    to_delete.append(room.room_id)

        for rid in to_delete:
            self.store.delete(rid)
        return len(to_delete)
