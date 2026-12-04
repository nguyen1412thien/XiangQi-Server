#!/usr/bin/env python3
"""Quản lý phòng chơi Cờ Tướng PvP Online, kiểm tra nước đi và đồng hồ thời gian thực."""

import random
import secrets
import string
import threading
import time

ROWS = 10
COLS = 9
REMATCH_TTL_MS = 30_000

ROOMS = {}
ROOMS_LOCK = threading.Lock()


def create_initial_board():
    b = [[None for _ in range(COLS)] for _ in range(ROWS)]
    b[0] = ["bR", "bH", "bE", "bA", "bK", "bA", "bE", "bH", "bR"]
    b[2][1] = "bC"
    b[2][7] = "bC"
    for c in (0, 2, 4, 6, 8):
        b[3][c] = "bP"

    b[9] = ["rR", "rH", "rE", "rA", "rK", "rA", "rE", "rH", "rR"]
    b[7][1] = "rC"
    b[7][7] = "rC"
    for c in (0, 2, 4, 6, 8):
        b[6][c] = "rP"
    return b


def clone_board(board):
    return [row[:] for row in board]


def in_bounds(r, c):
    return 0 <= r < ROWS and 0 <= c < COLS


def in_palace(r, c, side):
    if c < 3 or c > 5:
        return False
    return (7 <= r <= 9) if side == "r" else (0 <= r <= 2)


def get_pseudo_moves(board, r, c):
    piece = board[r][c]
    if not piece:
        return []
    side, ptype = piece[0], piece[1]
    moves = []

    def add_if_valid(tr, tc):
        if not in_bounds(tr, tc):
            return
        target = board[tr][tc]
        if not target or target[0] != side:
            moves.append((tr, tc))

    if ptype == "K":
        for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            if in_palace(r + dr, c + dc, side):
                add_if_valid(r + dr, c + dc)
    elif ptype == "A":
        for dr, dc in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
            if in_palace(r + dr, c + dc, side):
                add_if_valid(r + dr, c + dc)
    elif ptype == "E":
        for dr, dc in ((2, 2), (2, -2), (-2, 2), (-2, -2)):
            nr, nc = r + dr, c + dc
            if not in_bounds(nr, nc):
                continue
            if side == "r" and nr < 5:
                continue
            if side == "b" and nr > 4:
                continue
            if not board[r + dr // 2][c + dc // 2]:
                add_if_valid(nr, nc)
    elif ptype == "H":
        jumps = (
            (-2, -1, -1, 0), (-2, 1, -1, 0),
            (2, -1, 1, 0), (2, 1, 1, 0),
            (-1, -2, 0, -1), (1, -2, 0, -1),
            (-1, 2, 0, 1), (1, 2, 0, 1),
        )
        for dr, dc, lr, lc in jumps:
            mr, mc = r + lr, c + lc
            if in_bounds(mr, mc) and not board[mr][mc]:
                add_if_valid(r + dr, c + dc)
    elif ptype == "R":
        for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nr, nc = r + dr, c + dc
            while in_bounds(nr, nc):
                if not board[nr][nc]:
                    moves.append((nr, nc))
                else:
                    if board[nr][nc][0] != side:
                        moves.append((nr, nc))
                    break
                nr += dr
                nc += dc
    elif ptype == "C":
        for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nr, nc = r + dr, c + dc
            jumped = False
            while in_bounds(nr, nc):
                if not jumped:
                    if not board[nr][nc]:
                        moves.append((nr, nc))
                    else:
                        jumped = True
                else:
                    if board[nr][nc]:
                        if board[nr][nc][0] != side:
                            moves.append((nr, nc))
                        break
                nr += dr
                nc += dc
    elif ptype == "P":
        fwd = -1 if side == "r" else 1
        add_if_valid(r + fwd, c)
        crossed = (r <= 4) if side == "r" else (r >= 5)
        if crossed:
            add_if_valid(r, c - 1)
            add_if_valid(r, c + 1)

    return moves


def find_king(board, side):
    target = side + "K"
    for r in range(ROWS):
        for c in range(3, 6):
            if board[r][c] == target:
                return (r, c)
    return None


def kings_facing(board):
    rk = find_king(board, "r")
    bk = find_king(board, "b")
    if not rk or not bk or rk[1] != bk[1]:
        return False
    col = rk[1]
    for r in range(bk[0] + 1, rk[0]):
        if board[r][col]:
            return False
    return True


def is_in_check(board, side):
    if kings_facing(board):
        return True
    king = find_king(board, side)
    if not king:
        return True
    opp = "b" if side == "r" else "r"
    for r in range(ROWS):
        for c in range(COLS):
            p = board[r][c]
            if p and p[0] == opp:
                if king in get_pseudo_moves(board, r, c):
                    return True
    return False


def apply_move(board, from_r, from_c, to_r, to_c):
    nxt = clone_board(board)
    nxt[to_r][to_c] = nxt[from_r][from_c]
    nxt[from_r][from_c] = None
    return nxt


def is_legal_move(board, side, from_r, from_c, to_r, to_c):
    if not (in_bounds(from_r, from_c) and in_bounds(to_r, to_c)):
        return False
    p = board[from_r][from_c]
    if not p or p[0] != side:
        return False
    if (to_r, to_c) not in get_pseudo_moves(board, from_r, from_c):
        return False
    nxt = apply_move(board, from_r, from_c, to_r, to_c)
    return not is_in_check(nxt, side)


def has_any_legal_move(board, side):
    for r in range(ROWS):
        for c in range(COLS):
            p = board[r][c]
            if p and p[0] == side:
                for tr, tc in get_pseudo_moves(board, r, c):
                    if not is_in_check(apply_move(board, r, c, tr, tc), side):
                        return True
    return False


def board_key(board, turn):
    return turn + "|" + "/".join("".join(piece or "." for piece in row) for row in board)


def get_legal_moves(board, side):
    moves = []
    for r in range(ROWS):
        for c in range(COLS):
            piece = board[r][c]
            if not piece or piece[0] != side:
                continue
            for tr, tc in get_pseudo_moves(board, r, c):
                if not is_in_check(apply_move(board, r, c, tr, tc), side):
                    moves.append((r, c, tr, tc))
    return moves


def to_notation(board, from_r, from_c, to_r, to_c):
    piece = board[from_r][from_c]
    side, piece_type = piece[0], piece[1]
    number = lambda column: COLS - column if side == "r" else column + 1
    prefix = piece_type + str(number(from_c))

    if piece_type != "K":
        same_rows = [r for r in range(ROWS) if board[r][from_c] == piece]
        if len(same_rows) > 1:
            same_rows.sort(reverse=(side == "b"))
            index = same_rows.index(from_r)
            marker = "+" if index == 0 else "-" if index == len(same_rows) - 1 else "="
            prefix = marker + piece_type

    if from_r == to_r:
        return f"{prefix}={number(to_c)}"

    advancing = to_r < from_r if side == "r" else to_r > from_r
    direction = "+" if advancing else "-"
    target = abs(to_r - from_r) if piece_type in ("R", "C", "K", "P") else number(to_c)
    return f"{prefix}{direction}{target}"


def repetition_outcome(room):
    moves = room["moves"]
    if len(moves) < 4:
        return None
    position_keys = room.get("positionKeys", [])
    if not position_keys or position_keys.count(position_keys[-1]) < 3:
        return None

    board = create_initial_board()
    boards = [board]
    identities = [[f"{r},{c}" if board[r][c] else None for c in range(COLS)] for r in range(ROWS)]
    identity_boards = [identities]
    reconstructed_keys = [board_key(board, "r")]

    for item in moves:
        move = item["move"]
        board = apply_move(board, move["fromR"], move["fromC"], move["toR"], move["toC"])
        boards.append(board)
        next_ids = [row[:] for row in identities]
        next_ids[move["toR"]][move["toC"]] = next_ids[move["fromR"]][move["fromC"]]
        next_ids[move["fromR"]][move["fromC"]] = None
        identities = next_ids
        identity_boards.append(identities)
        reconstructed_keys.append(board_key(board, "b" if item["side"] == "r" else "r"))

    current_key = reconstructed_keys[-1]
    occurrences = [index for index, key in enumerate(reconstructed_keys) if key == current_key]
    if len(occurrences) < 3:
        return None

    cycle_start, cycle_end = occurrences[-3], occurrences[-1]
    offenders = []
    for side in ("r", "b"):
        side_moves = []
        for index in range(cycle_start, cycle_end):
            item = moves[index]
            if item["side"] != side:
                continue
            next_board = boards[index + 1]
            next_ids = identity_boards[index + 1]
            targets = {
                next_ids[to_r][to_c]
                for _, _, to_r, to_c in get_legal_moves(next_board, side)
                if next_board[to_r][to_c] and next_board[to_r][to_c][0] != side
                and next_ids[to_r][to_c] is not None
            }
            side_moves.append((item.get("inCheck", False), targets))

        if not side_moves:
            continue
        if all(is_check for is_check, _ in side_moves):
            offenders.append(side)
            continue
        common_targets = set(side_moves[0][1])
        for _, targets in side_moves[1:]:
            common_targets.intersection_update(targets)
        if common_targets:
            offenders.append(side)

    if len(offenders) == 1:
        return ("b" if offenders[0] == "r" else "r", "perpetual-check-or-chase")
    return (None, "repetition-draw")


def _gen_room_id():
    alphabet = string.ascii_uppercase + string.digits
    while True:
        rid = "".join(random.choice(alphabet) for _ in range(6))
        if rid not in ROOMS:
            return rid


def _tick_clocks_locked(room):
    """Cập nhật đồng hồ hiện tại và kiểm tra hết giờ (gọi khi đang giữ room['lock'])."""
    if room["status"] != "playing":
        return
    now = time.time()
    elapsed = max(0.0, now - room["lastTick"])
    room["lastTick"] = now
    turn = room["turn"]

    if room["gameTimeSec"] > 0:
        if turn == "r":
            room["redTimeLeft"] = max(0.0, room["redTimeLeft"] - elapsed)
            if room["redTimeLeft"] <= 0:
                room["status"] = "finished"
                room["winner"] = "b"
                room["endReason"] = "timeout_game"
                _notify_locked(room)
                return
        else:
            room["blackTimeLeft"] = max(0.0, room["blackTimeLeft"] - elapsed)
            if room["blackTimeLeft"] <= 0:
                room["status"] = "finished"
                room["winner"] = "r"
                room["endReason"] = "timeout_game"
                _notify_locked(room)
                return

    if room["moveTimeoutSec"] > 0:
        room["moveTimeLeft"] = max(0.0, room["moveTimeLeft"] - elapsed)
        if room["moveTimeLeft"] <= 0:
            room["status"] = "finished"
            room["winner"] = "b" if turn == "r" else "r"
            room["endReason"] = "timeout_move"
            _notify_locked(room)


def serialize_room(room):
    return {
        "roomId": room["roomId"],
        "status": room["status"],
        "hostSideConfig": room["hostSideConfig"],
        "hostSide": room["hostSide"],
        "guestSide": room["guestSide"],
        "playersJoined": (1 if room["hostToken"] else 0) + (1 if room["guestToken"] else 0),
        "gameTimeSec": room["gameTimeSec"],
        "moveTimeoutSec": room["moveTimeoutSec"],
        "randomTime": room["randomTime"],
        "randomMoveTimeout": room["randomMoveTimeout"],
        "redTimeLeft": round(room["redTimeLeft"], 1),
        "blackTimeLeft": round(room["blackTimeLeft"], 1),
        "moveTimeLeft": round(room["moveTimeLeft"], 1),
        "turn": room["turn"],
        "board": clone_board(room["board"]),
        "moves": room["moves"][:],
        "chat": room["chat"][-80:],
        "winner": room["winner"],
        "endReason": room["endReason"],
        "repetitionReason": room.get("repetitionReason"),
        "drawOffer": room["drawOffer"],
        "gameId": room["gameId"],
        "rematchOffer": room["rematchOffer"],
        "rematchResult": room["rematchResult"],
        "version": room["version"],
    }


def _notify_locked(room):
    room["version"] += 1
    with room["cond"]:
        room["cond"].notify_all()


def create_room(host_side="r", game_time_sec=600, move_timeout_sec=60):
    with ROOMS_LOCK:
        rid = _gen_room_id()
        random_time = game_time_sec == "random"
        resolved_game_time = random.choice([300, 600, 900]) if random_time else int(game_time_sec or 0)

        random_move = move_timeout_sec == "random"
        resolved_move_timeout = random.choice([30, 60]) if random_move else int(move_timeout_sec or 0)

        if host_side == "random":
            resolved_host_side = random.choice(["r", "b"])
        elif host_side in ("r", "b"):
            resolved_host_side = host_side
        else:
            resolved_host_side = "r"

        guest_side = "b" if resolved_host_side == "r" else "r"
        host_token = secrets.token_hex(16)

        room = {
            "roomId": rid,
            "lock": threading.Lock(),
            "cond": threading.Condition(),
            "status": "waiting",
            "hostSideConfig": host_side,
            "hostSide": resolved_host_side,
            "guestSide": guest_side,
            "hostToken": host_token,
            "guestToken": None,
            "gameTimeSec": resolved_game_time,
            "moveTimeoutSec": resolved_move_timeout,
            "randomTime": random_time,
            "randomMoveTimeout": random_move,
            "redTimeLeft": float(resolved_game_time),
            "blackTimeLeft": float(resolved_game_time),
            "moveTimeLeft": float(resolved_move_timeout),
            "lastTick": time.time(),
            "turn": "r",
            "board": create_initial_board(),
            "positionKeys": [board_key(create_initial_board(), "r")],
            "moves": [],
            "chat": [],
            "winner": None,
            "endReason": None,
            "repetitionReason": None,
            "drawOffer": None,
            "gameId": 1,
            "rematchOffer": None,
            "rematchResult": None,
            "rematchTimer": None,
            "rematchRequests": set(),
            "version": 1,
        }
        ROOMS[rid] = room
        return {
            "ok": True,
            "roomId": rid,
            "playerToken": host_token,
            "side": resolved_host_side,
            "role": "host",
            "room": serialize_room(room),
        }


def join_room(room_id, player_token=None):
    with ROOMS_LOCK:
        room = ROOMS.get(room_id.upper())
    if not room:
        return {"ok": False, "error": "Không tìm thấy phòng."}

    with room["lock"]:
        _expire_rematch_locked(room)
        _tick_clocks_locked(room)
        if player_token and player_token == room["hostToken"]:
            return {
                "ok": True,
                "roomId": room["roomId"],
                "playerToken": player_token,
                "side": room["hostSide"],
                "role": "host",
                "room": serialize_room(room),
            }
        if player_token and player_token == room["guestToken"]:
            return {
                "ok": True,
                "roomId": room["roomId"],
                "playerToken": player_token,
                "side": room["guestSide"],
                "role": "guest",
                "room": serialize_room(room),
            }
        if room["guestToken"] is not None:
            return {"ok": False, "error": "Phòng đã đủ 2 người chơi."}

        guest_token = secrets.token_hex(16)
        if room["rematchOffer"]:
            _finish_rematch_locked(room, "cancelled")
        room["rematchResult"] = None
        room["rematchRequests"].clear()
        room["guestToken"] = guest_token
        if room["status"] == "waiting":
            room["status"] = "playing"
            room["lastTick"] = time.time()
            room["chat"].append({
                "id": secrets.token_hex(6),
                "side": "sys",
                "text": "Đối phương đã vào phòng. Trận đấu bắt đầu!",
                "ts": time.strftime("%H:%M"),
            })
        _notify_locked(room)
        return {
            "ok": True,
            "roomId": room["roomId"],
            "playerToken": guest_token,
            "side": room["guestSide"],
            "role": "guest",
            "room": serialize_room(room),
        }


def get_room_state(room_id):
    with ROOMS_LOCK:
        room = ROOMS.get(room_id.upper())
    if not room:
        return None
    with room["lock"]:
        _expire_rematch_locked(room)
        _tick_clocks_locked(room)
        return serialize_room(room)


def _seat_for_token(room, token):
    if token and token == room["hostToken"]:
        return "host"
    if token and token == room["guestToken"]:
        return "guest"
    return None


def _side_for_token(room, token):
    seat = _seat_for_token(room, token)
    return room[seat + "Side"] if seat else None


def _matches_game(room, game_id):
    # Legacy gameplay requests can only belong to the original game.
    if game_id is None:
        return room["gameId"] == 1
    return type(game_id) is int and game_id == room["gameId"]


def make_room_move(room_id, player_token, move, notation, game_id=None):
    with ROOMS_LOCK:
        room = ROOMS.get(room_id.upper())
    if not room:
        return {"ok": False, "error": "Không tìm thấy phòng."}

    with room["lock"]:
        _expire_rematch_locked(room)
        if not _matches_game(room, game_id):
            return {"ok": False, "error": "Lệnh thuộc ván cờ khác."}
        _tick_clocks_locked(room)
        if room["status"] != "playing":
            return {"ok": False, "error": "Ván đấu chưa bắt đầu hoặc đã kết thúc."}
        side = _side_for_token(room, player_token)
        if not side or side != room["turn"]:
            return {"ok": False, "error": "Chưa tới lượt của bạn."}

        fr, fc = int(move["fromR"]), int(move["fromC"])
        tr, tc = int(move["toR"]), int(move["toC"])
        if not is_legal_move(room["board"], side, fr, fc, tr, tc):
            return {"ok": False, "error": "Nước đi không hợp lệ."}

        room["drawOffer"] = None
        board_before = room["board"]
        captured = board_before[tr][tc]
        notation = to_notation(board_before, fr, fc, tr, tc)
        room["board"] = apply_move(board_before, fr, fc, tr, tc)
        opp = "b" if side == "r" else "r"
        in_check = is_in_check(room["board"], opp)
        room["moves"].append({
            "side": side,
            "move": {"fromR": fr, "fromC": fc, "toR": tr, "toC": tc},
            "notation": notation,
            "captured": captured,
            "inCheck": in_check,
        })

        room["turn"] = opp
        room.setdefault("positionKeys", []).append(board_key(room["board"], opp))
        if not has_any_legal_move(room["board"], opp):
            room["status"] = "finished"
            room["winner"] = side
            room["endReason"] = "checkmate" if in_check else "stalemate"
        else:
            repetition = repetition_outcome(room)
            if repetition:
                room["status"] = "finished"
                room["winner"], repetition_reason = repetition
                room["endReason"] = "draw_repetition" if room["winner"] is None else "perpetual"
                room["repetitionReason"] = repetition_reason
            else:
                room["moveTimeLeft"] = float(room["moveTimeoutSec"])
                room["lastTick"] = time.time()

        _notify_locked(room)
        return {"ok": True, "room": serialize_room(room)}


def add_room_chat(room_id, player_token, text):
    with ROOMS_LOCK:
        room = ROOMS.get(room_id.upper())
    if not room:
        return {"ok": False, "error": "Không tìm thấy phòng."}
    clean = (text or "").strip()
    if not clean:
        return {"ok": False, "error": "Tin nhắn trống."}

    with room["lock"]:
        _expire_rematch_locked(room)
        seat = _seat_for_token(room, player_token)
        if not seat:
            return {"ok": False, "error": "Không có quyền gửi tin nhắn trong phòng này."}
        room["chat"].append({
            "id": secrets.token_hex(6),
            "side": room[seat + "Side"],
            "fromSeat": seat,
            "text": clean[:400],
            "ts": time.strftime("%H:%M"),
        })
        _notify_locked(room)
        return {"ok": True, "room": serialize_room(room)}


def resign_room(room_id, player_token, game_id=None):
    with ROOMS_LOCK:
        room = ROOMS.get(room_id.upper())
    if not room:
        return {"ok": False, "error": "Không tìm thấy phòng."}
    with room["lock"]:
        _expire_rematch_locked(room)
        if not _matches_game(room, game_id):
            return {"ok": False, "error": "Lệnh thuộc ván cờ khác."}
        _tick_clocks_locked(room)
        side = _side_for_token(room, player_token)
        if not side or room["status"] != "playing":
            return {"ok": False, "error": "Không thể đầu hàng lúc này."}
        room["status"] = "finished"
        room["winner"] = "b" if side == "r" else "r"
        room["endReason"] = "resign"
        _notify_locked(room)
        return {"ok": True, "room": serialize_room(room)}


def offer_room_draw(room_id, player_token, accept=False, decline=False, game_id=None):
    with ROOMS_LOCK:
        room = ROOMS.get(room_id.upper())
    if not room:
        return {"ok": False, "error": "Không tìm thấy phòng."}
    with room["lock"]:
        _expire_rematch_locked(room)
        if not _matches_game(room, game_id):
            return {"ok": False, "error": "Lệnh thuộc ván cờ khác."}
        side = _side_for_token(room, player_token)
        if not side:
            return {"ok": False, "error": "Không có quyền trong phòng này."}
        _tick_clocks_locked(room)
        if room["status"] != "playing":
            return {"ok": False, "error": "Ván đấu đang không diễn ra."}
        opponent = "b" if side == "r" else "r"
        if accept or decline:
            if room["drawOffer"] != opponent:
                return {"ok": False, "error": "Lời mời hòa đã hết hiệu lực."}
            room["drawOffer"] = None
            if accept:
                room["status"] = "finished"
                room["winner"] = None
                room["endReason"] = "draw"
        elif room["drawOffer"] is None:
            room["drawOffer"] = side
        else:
            return {"ok": False, "error": "Đã có lời mời hòa."}
        _notify_locked(room)
        return {"ok": True, "room": serialize_room(room)}


def _now_ms():
    return time.time_ns() // 1_000_000


def _finish_rematch_locked(room, status):
    room["rematchResult"] = {**room["rematchOffer"], "status": status}
    room["rematchOffer"] = None
    room["rematchTimer"].cancel()
    room["rematchTimer"] = None


def _expire_rematch_locked(room):
    offer = room["rematchOffer"]
    if offer and _now_ms() >= offer["expiresAtMs"]:
        _finish_rematch_locked(room, "expired")
        _notify_locked(room)


def _schedule_rematch_expiry_locked(room, offer):
    def expire():
        with room["lock"]:
            if room["rematchOffer"] is not offer:
                return
            _expire_rematch_locked(room)
            if room["rematchOffer"] is offer:
                _schedule_rematch_expiry_locked(room, offer)

    delay = max(0, offer["expiresAtMs"] - _now_ms()) / 1000
    timer = threading.Timer(delay, expire)
    timer.daemon = True
    room["rematchTimer"] = timer
    timer.start()


def _start_rematch_locked(room, swap_sides):
    if swap_sides:
        room["hostSide"], room["guestSide"] = room["guestSide"], room["hostSide"]
    room["gameId"] += 1
    room["rematchRequests"].clear()
    room["board"] = create_initial_board()
    room["positionKeys"] = [board_key(room["board"], "r")]
    room["moves"] = []
    room["turn"] = "r"
    room["winner"] = None
    room["endReason"] = None
    room["repetitionReason"] = None
    room["drawOffer"] = None
    room["redTimeLeft"] = float(room["gameTimeSec"])
    room["blackTimeLeft"] = float(room["gameTimeSec"])
    room["moveTimeLeft"] = float(room["moveTimeoutSec"])
    room["lastTick"] = time.time()
    room["status"] = "playing"


def rematch_room(room_id, player_token, action=None, swap_sides=None, game_id=None,
                 offer_id=None, request_id=None):
    room = get_room_object(room_id)
    if not room:
        return {"ok": False, "error": "Không tìm thấy phòng."}
    with room["lock"]:
        if action not in ("offer", "accept", "decline", "cancel"):
            return {"ok": False, "error": "Thao tác đánh lại không hợp lệ."}
        _expire_rematch_locked(room)
        seat = _seat_for_token(room, player_token)
        if not seat:
            return {"ok": False, "error": "Không có quyền trong phòng này."}

        offer = room["rematchOffer"]
        if action == "offer":
            if type(game_id) is not int or type(swap_sides) is not bool:
                return {"ok": False, "error": "Cần gameId và swapSides hợp lệ."}
            if request_id is not None and (not isinstance(request_id, str) or not 1 <= len(request_id) <= 128):
                return {"ok": False, "error": "requestId không hợp lệ."}
            if game_id != room["gameId"] or room["status"] != "finished" or not room["guestToken"]:
                return {"ok": False, "error": "Chỉ có thể mời đánh lại sau khi ván kết thúc và phòng đủ hai người."}
            request_key = (seat, request_id)
            if request_id is not None and request_key in room["rematchRequests"]:
                return {"ok": True, "room": serialize_room(room)}
            if offer:
                return {"ok": False, "error": "Đã có lời mời đánh lại đang chờ."}
            offer = {
                "id": secrets.token_hex(16),
                "gameId": game_id,
                "fromSeat": seat,
                "swapSides": swap_sides,
                "expiresAtMs": _now_ms() + REMATCH_TTL_MS,
            }
            room["rematchOffer"] = offer
            room["rematchResult"] = None
            if request_id is not None:
                room["rematchRequests"].add(request_key)
            _schedule_rematch_expiry_locked(room, offer)
        else:
            if not offer or offer["id"] != offer_id:
                return {"ok": False, "error": "Lời mời đánh lại đã hết hiệu lực."}
            if (seat == offer["fromSeat"]) != (action == "cancel"):
                return {"ok": False, "error": "Bạn không có quyền thực hiện thao tác này."}
            outcome = {"accept": "accepted", "decline": "declined", "cancel": "cancelled"}[action]
            _finish_rematch_locked(room, outcome)
            if action == "accept":
                _start_rematch_locked(room, offer["swapSides"])

        _notify_locked(room)
        return {"ok": True, "room": serialize_room(room)}


def get_room_object(room_id):
    with ROOMS_LOCK:
        return ROOMS.get(room_id.upper())
