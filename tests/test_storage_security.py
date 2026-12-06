"""Unit tests for FileSaveStore security (Path Traversal), atomic writes, and caching."""

import json
import os
import tempfile
import unittest

from app.storage.file_saves import FileSaveStore, sanitize_save_id


class FileSaveStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saves_dir = os.path.join(self.tmp.name, "saved_games")
        self.json_path = os.path.join(self.tmp.name, "current-game.json")
        self.md_path = os.path.join(self.tmp.name, "current-game.md")
        self.store = FileSaveStore(self.saves_dir, self.json_path, self.md_path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_sanitize_save_id_blocks_path_traversal(self):
        for bad in ("../secret", "../../etc/passwd", "a/b", "a\\b", ".hidden", "foo.json", "", "a" * 65, 123):
            with self.assertRaises(ValueError, msg=f"Should reject {bad!r}"):
                sanitize_save_id(bad)

        self.assertEqual(sanitize_save_id("game_2026-12-06"), "game_2026-12-06")

    def test_save_list_cache_and_delete(self):
        sid = self.store.save_game({"id": "match_01", "name": "Match 1", "moves": [{"notation": "C2=5"}]})
        self.assertEqual(sid, "match_01")
        saves = self.store.list_saves()
        self.assertEqual(len(saves), 1)
        self.assertEqual(saves[0]["moveCount"], 1)

        # Remove file behind the scenes to prove list_saves() serves from cache
        os.remove(os.path.join(self.saves_dir, "match_01.json"))
        self.assertEqual(len(self.store.list_saves()), 1)

        # Delete via store invalidates cache
        self.store.delete_save("match_01")
        self.assertEqual(self.store.list_saves(), [])

    def test_atomic_current_state_sync(self):
        self.store.write_current_state({
            "playerSide": "r",
            "aiLevel": 2,
            "turn": "b",
            "fen": "test-fen",
            "moves": [{"notation": "C2=5"}],
        })
        raw = self.store.read_current_state()
        parsed = json.loads(raw.decode("utf-8"))
        self.assertEqual(parsed["fen"], "test-fen")
        self.assertTrue(os.path.isfile(self.md_path))


if __name__ == "__main__":
    unittest.main()
