"""Pure Xiangqi rules engine: board, move generation, reverse-ray check, make/unmake, notation, repetition."""

from __future__ import annotations

from typing import Dict, FrozenSet, List, Optional, Sequence, Tuple

ROWS = 10
COLS = 9

Board = List[List[Optional[str]]]
IdentityBoard = List[List[Optional[str]]]

_ORTHOGONALS = ((1, 0), (-1, 0), (0, 1), (0, -1))
_DIAGONALS = ((1, 1), (1, -1), (-1, 1), (-1, -1))
_ELEPHANT_STEPS = ((2, 2), (2, -2), (-2, 2), (-2, -2))
_HORSE_JUMPS = (
    (-2, -1, -1, 0),
    (-2, 1, -1, 0),
    (2, -1, 1, 0),
    (2, 1, 1, 0),
    (-1, -2, 0, -1),
    (1, -2, 0, -1),
    (-1, 2, 0, 1),
    (1, 2, 0, 1),
)
# Reverse horse check from King: (dr_from_king, dc_from_king, leg_dr_from_king, leg_dc_from_king)
_REVERSE_HORSE_CHECKS = (
    (-2, -1, -1, -1),
    (-2, 1, -1, 1),
    (2, -1, 1, -1),
    (2, 1, 1, 1),
    (-1, -2, -1, -1),
    (1, -2, 1, -1),
    (-1, 2, -1, 1),
    (1, 2, 1, 1),
)


def create_initial_board() -> Board:
    b: Board = [[None for _ in range(COLS)] for _ in range(ROWS)]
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


def create_initial_identities(board: Board) -> IdentityBoard:
    return [[f"{r},{c}" if board[r][c] else None for c in range(COLS)] for r in range(ROWS)]


def clone_board(board: Board) -> Board:
    return [row[:] for row in board]


def in_bounds(r: int, c: int) -> bool:
    return 0 <= r < ROWS and 0 <= c < COLS


def in_palace(r: int, c: int, side: str) -> bool:
    if c < 3 or c > 5:
        return False
    return (7 <= r <= 9) if side == "r" else (0 <= r <= 2)


def find_king(board: Board, side: str) -> Optional[Tuple[int, int]]:
    target = side + "K"
    row_range = range(7, 10) if side == "r" else range(0, 3)
    for r in row_range:
        row = board[r]
        for c in range(3, 6):
            if row[c] == target:
                return (r, c)
    for r in range(ROWS):
        row = board[r]
        for c in range(3, 6):
            if row[c] == target:
                return (r, c)
    return None


def kings_facing(board: Board) -> bool:
    rk = find_king(board, "r")
    bk = find_king(board, "b")
    if not rk or not bk or rk[1] != bk[1]:
        return False
    col = rk[1]
    for r in range(bk[0] + 1, rk[0]):
        if board[r][col] is not None:
            return False
    return True


def is_in_check(board: Board, side: str) -> bool:
    """Reverse-ray check detection from the king's position (O(1), zero allocations)."""
    king = find_king(board, side)
    if not king:
        return True
    kr, kc = king
    opp = "b" if side == "r" else "r"
    opp_rook = opp + "R"
    opp_cannon = opp + "C"
    opp_king = opp + "K"
    opp_horse = opp + "H"
    opp_pawn = opp + "P"

    # 1. Orthogonal rays: Rook, Cannon (with 1 screen), and facing King
    for dr, dc in _ORTHOGONALS:
        nr, nc = kr + dr, kc + dc
        screen = False
        while 0 <= nr < ROWS and 0 <= nc < COLS:
            p = board[nr][nc]
            if p is not None:
                if not screen:
                    if p == opp_rook or p == opp_king:
                        return True
                    screen = True
                else:
                    if p == opp_cannon:
                        return True
                    break
            nr += dr
            nc += dc

    # 2. Reverse Knight checks (with leg-block check)
    for dr, dc, lr, lc in _REVERSE_HORSE_CHECKS:
        nr, nc = kr + dr, kc + dc
        if 0 <= nr < ROWS and 0 <= nc < COLS and board[nr][nc] == opp_horse:
            if board[kr + lr][kc + lc] is None:
                return True

    # 3. Opponent Pawn checks (forward from opponent's perspective or sideways)
    pawn_fwd_r = kr - 1 if side == "r" else kr + 1
    if 0 <= pawn_fwd_r < ROWS and board[pawn_fwd_r][kc] == opp_pawn:
        return True
    if kc - 1 >= 0 and board[kr][kc - 1] == opp_pawn:
        return True
    if kc + 1 < COLS and board[kr][kc + 1] == opp_pawn:
        return True

    return False


def get_pseudo_moves(board: Board, r: int, c: int) -> List[Tuple[int, int]]:
    piece = board[r][c]
    if not piece:
        return []
    side, ptype = piece[0], piece[1]
    moves: List[Tuple[int, int]] = []

    def add_if_valid(tr: int, tc: int) -> None:
        if not in_bounds(tr, tc):
            return
        target = board[tr][tc]
        if not target or target[0] != side:
            moves.append((tr, tc))

    if ptype == "K":
        for dr, dc in _ORTHOGONALS:
            if in_palace(r + dr, c + dc, side):
                add_if_valid(r + dr, c + dc)
    elif ptype == "A":
        for dr, dc in _DIAGONALS:
            if in_palace(r + dr, c + dc, side):
                add_if_valid(r + dr, c + dc)
    elif ptype == "E":
        for dr, dc in _ELEPHANT_STEPS:
            nr, nc = r + dr, c + dc
            if not in_bounds(nr, nc):
                continue
            if side == "r" and nr < 5:
                continue
            if side == "b" and nr > 4:
                continue
            if board[r + dr // 2][c + dc // 2] is None:
                add_if_valid(nr, nc)
    elif ptype == "H":
        for dr, dc, lr, lc in _HORSE_JUMPS:
            mr, mc = r + lr, c + lc
            if in_bounds(mr, mc) and board[mr][mc] is None:
                add_if_valid(r + dr, c + dc)
    elif ptype == "R":
        for dr, dc in _ORTHOGONALS:
            nr, nc = r + dr, c + dc
            while in_bounds(nr, nc):
                target = board[nr][nc]
                if target is None:
                    moves.append((nr, nc))
                else:
                    if target[0] != side:
                        moves.append((nr, nc))
                    break
                nr += dr
                nc += dc
    elif ptype == "C":
        for dr, dc in _ORTHOGONALS:
            nr, nc = r + dr, c + dc
            jumped = False
            while in_bounds(nr, nc):
                target = board[nr][nc]
                if not jumped:
                    if target is None:
                        moves.append((nr, nc))
                    else:
                        jumped = True
                else:
                    if target is not None:
                        if target[0] != side:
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


def apply_move(board: Board, from_r: int, from_c: int, to_r: int, to_c: int) -> Board:
    nxt = clone_board(board)
    nxt[to_r][to_c] = nxt[from_r][from_c]
    nxt[from_r][from_c] = None
    return nxt


def _leaves_king_in_check(board: Board, side: str, fr: int, fc: int, tr: int, tc: int) -> bool:
    """Make/unmake in-place to avoid allocating a cloned board."""
    moving = board[fr][fc]
    captured = board[tr][tc]
    board[tr][tc] = moving
    board[fr][fc] = None
    try:
        return is_in_check(board, side)
    finally:
        board[fr][fc] = moving
        board[tr][tc] = captured


def is_legal_move(board: Board, side: str, from_r: int, from_c: int, to_r: int, to_c: int) -> bool:
    if not (in_bounds(from_r, from_c) and in_bounds(to_r, to_c)):
        return False
    p = board[from_r][from_c]
    if not p or p[0] != side:
        return False
    if (to_r, to_c) not in get_pseudo_moves(board, from_r, from_c):
        return False
    return not _leaves_king_in_check(board, side, from_r, from_c, to_r, to_c)


def has_any_legal_move(board: Board, side: str) -> bool:
    for r in range(ROWS):
        row = board[r]
        for c in range(COLS):
            p = row[c]
            if p and p[0] == side:
                for tr, tc in get_pseudo_moves(board, r, c):
                    if not _leaves_king_in_check(board, side, r, c, tr, tc):
                        return True
    return False


def get_legal_moves(board: Board, side: str) -> List[Tuple[int, int, int, int]]:
    moves: List[Tuple[int, int, int, int]] = []
    for r in range(ROWS):
        row = board[r]
        for c in range(COLS):
            piece = row[c]
            if not piece or piece[0] != side:
                continue
            for tr, tc in get_pseudo_moves(board, r, c):
                if not _leaves_king_in_check(board, side, r, c, tr, tc):
                    moves.append((r, c, tr, tc))
    return moves


def board_key(board: Board, turn: str) -> str:
    return turn + "|" + "/".join("".join(piece or "." for piece in row) for row in board)


def compute_attacked_target_ids(board: Board, ids: IdentityBoard, side: str) -> FrozenSet[str]:
    targets = set()
    for _, _, to_r, to_c in get_legal_moves(board, side):
        target_piece = board[to_r][to_c]
        if target_piece and target_piece[0] != side:
            tid = ids[to_r][to_c]
            if tid is not None:
                targets.add(tid)
    return frozenset(targets)


def to_notation(board: Board, from_r: int, from_c: int, to_r: int, to_c: int) -> str:
    piece = board[from_r][from_c]
    if not piece:
        return ""
    side, piece_type = piece[0], piece[1]
    number = (lambda column: COLS - column) if side == "r" else (lambda column: column + 1)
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


def evaluate_repetition_cycle(
    moves: Sequence[dict],
    occurrences: Sequence[int],
    move_targets: Optional[Sequence[FrozenSet[str]]] = None,
) -> Optional[Tuple[Optional[str], str]]:
    """Evaluate 3-fold repetition using precomputed per-move attackedTargets (O(cycle_len))."""
    if len(moves) < 4 or len(occurrences) < 3:
        return None

    cycle_start, cycle_end = occurrences[-3], occurrences[-1]
    offenders: List[str] = []
    for side in ("r", "b"):
        side_moves = []
        for index in range(cycle_start, cycle_end):
            item = moves[index]
            if item["side"] != side:
                continue
            targets = (
                move_targets[index]
                if move_targets is not None and index < len(move_targets)
                else item.get("attackedTargets", frozenset())
            )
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
