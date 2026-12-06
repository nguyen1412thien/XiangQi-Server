"""Unit tests for the optimized Xiangqi domain engine."""

import unittest

from app.domain.xiangqi import (
    board_key,
    compute_attacked_target_ids,
    create_initial_board,
    create_initial_identities,
    evaluate_repetition_cycle,
    get_legal_moves,
    has_any_legal_move,
    is_in_check,
    is_legal_move,
    to_notation,
)


def _empty_board():
    return [[None for _ in range(9)] for _ in range(10)]


class XiangqiEngineTests(unittest.TestCase):
    def test_initial_opening_legal_moves(self):
        board = create_initial_board()
        self.assertEqual(len(get_legal_moves(board, "r")), 44)
        self.assertEqual(len(get_legal_moves(board, "b")), 44)
        self.assertFalse(is_in_check(board, "r"))
        self.assertFalse(is_in_check(board, "b"))

    def test_reverse_ray_check_detection(self):
        # 1. Kings facing
        b = _empty_board()
        b[0][4] = "bK"
        b[9][4] = "rK"
        self.assertTrue(is_in_check(b, "r"))
        self.assertTrue(is_in_check(b, "b"))

        # Blocked by a piece -> not facing, but Cannon checks with 1 screen!
        b[5][4] = "bC"
        self.assertFalse(is_in_check(b, "r"))
        b[6][4] = "rP"  # screen between bC(5,4) and rK(9,4)
        self.assertTrue(is_in_check(b, "r"))

        # 2. Horse check with and without leg block
        b = _empty_board()
        b[0][4] = "bK"
        b[9][4] = "rK"
        b[8][4] = "rA"  # block kings facing
        b[7][3] = "bH"
        self.assertTrue(is_in_check(b, "r"))
        b[8][3] = "rP"  # block horse leg at (8, 3) -> wait: knight at (7,3) to (9,4) leg is (8,3)
        self.assertFalse(is_in_check(b, "r"))

        # 3. Pawn check (forward and sideways)
        b = _empty_board()
        b[0][4] = "bK"
        b[9][4] = "rK"
        b[8][4] = "bP"
        self.assertTrue(is_in_check(b, "r"))
        b[8][4] = "rA"
        b[9][3] = "bP"
        self.assertTrue(is_in_check(b, "r"))

    def test_checkmate_and_notation(self):
        board = create_initial_board()
        # Cannon to center: C2=5 -> (7,7) to (7,4)
        self.assertTrue(is_legal_move(board, "r", 7, 7, 7, 4))
        self.assertEqual(to_notation(board, 7, 7, 7, 4), "C2=5")

        # Simple checkmate position: Red Rook at (0, 3) protected by Rook at (1, 3), Black King trapped
        b = _empty_board()
        b[0][4] = "bK"
        b[9][4] = "rK"
        b[1][4] = "rP"  # blocks downward, also checks
        b[0][3] = "rR"  # checks horizontally
        b[1][3] = "rR"  # protects (0,3) and blocks (1,5) escape
        self.assertTrue(is_in_check(b, "b"))
        self.assertFalse(has_any_legal_move(b, "b"))

    def test_incremental_repetition_perpetual_check(self):
        # Construct a 4-ply perpetual check cycle by Red Rook
        b = _empty_board()
        b[0][4] = "bK"
        b[9][3] = "rK"
        b[1][0] = "rR"
        ids = create_initial_identities(b)

        moves = []
        move_targets = []
        occ_map = {board_key(b, "r"): [0]}

        cycle = [
            ("r", 1, 0, 0, 0),  # Red Rook checks at row 0
            ("b", 0, 4, 0, 5),  # Black King steps to col 5
            ("r", 0, 0, 1, 0),  # Red Rook retreats? Wait: to repeat, Red must check again on col 5 or same pos
        ]
        # Let's do a true 4-ply cycle:
        # Ply 1: rR (1,0)->(0,0) check! (bK at 0,4)
        # Ply 2: bK (0,4)->(1,4)
        # Ply 3: rR (0,0)->(1,0) check! (bK at 1,4)
        # Ply 4: bK (1,4)->(0,4) -> back to initial position!
        cycle = [
            ("r", 1, 0, 0, 0),
            ("b", 0, 4, 1, 4),
            ("r", 0, 0, 1, 0),
            ("b", 1, 4, 0, 4),
        ]
        # Repeat 2 times so initial position appears 3 times (at 0, 4, 8)
        for _ in range(2):
            for side, fr, fc, tr, tc in cycle:
                b[tr][tc] = b[fr][fc]
                b[fr][fc] = None
                ids[tr][tc] = ids[fr][fc]
                ids[fr][fc] = None
                opp = "b" if side == "r" else "r"
                in_chk = is_in_check(b, opp)
                targets = compute_attacked_target_ids(b, ids, side)
                moves.append({"side": side, "inCheck": in_chk})
                move_targets.append(targets)
                k = board_key(b, opp)
                occ_map.setdefault(k, []).append(len(moves))

        res = evaluate_repetition_cycle(moves, occ_map[board_key(b, "r")], move_targets)
        self.assertEqual(res, ("b", "perpetual-check-or-chase"))


if __name__ == "__main__":
    unittest.main()
