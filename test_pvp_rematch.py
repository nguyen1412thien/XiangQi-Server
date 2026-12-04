"""Regression checks for the rematch contract shared by the three clients."""

import unittest

import pvp_rooms


class RematchContractTests(unittest.TestCase):
    def setUp(self):
        host = pvp_rooms.create_room(host_side="r")
        self.room_id = host["roomId"]
        self.host_token = host["playerToken"]
        self.guest_token = pvp_rooms.join_room(self.room_id)["playerToken"]

    def tearDown(self):
        with pvp_rooms.ROOMS_LOCK:
            room = pvp_rooms.ROOMS.pop(self.room_id)
        with room["lock"]:
            if room["rematchTimer"]:
                room["rematchTimer"].cancel()

    def offer(self, sender, swap_sides, game_id, request_id):
        result = pvp_rooms.rematch_room(
            self.room_id, sender, "offer", swap_sides, game_id, request_id=request_id
        )
        self.assertTrue(result["ok"], result)
        return result["room"]["rematchOffer"]["id"]

    def test_cancel_decline_then_swap_and_keep(self):
        self.assertTrue(pvp_rooms.resign_room(self.room_id, self.host_token)["ok"])
        cancelled = self.offer(self.host_token, True, 1, "cancel")
        result = pvp_rooms.rematch_room(self.room_id, self.host_token, "cancel", offer_id=cancelled)
        self.assertEqual(result["room"]["rematchResult"]["status"], "cancelled")

        declined = self.offer(self.guest_token, False, 1, "decline")
        result = pvp_rooms.rematch_room(self.room_id, self.host_token, "decline", offer_id=declined)
        self.assertEqual(result["room"]["rematchResult"]["status"], "declined")
        self.assertEqual(result["room"]["gameId"], 1)

        swapped = self.offer(self.host_token, True, 1, "swap")
        self.assertEqual(self.offer(self.host_token, True, 1, "swap"), swapped)
        result = pvp_rooms.rematch_room(self.room_id, self.guest_token, "accept", offer_id=swapped)
        self.assertEqual(result["room"]["gameId"], 2)
        self.assertEqual(result["room"]["status"], "playing")
        self.assertEqual(result["room"]["moves"], [])
        self.assertEqual((result["room"]["hostSide"], result["room"]["guestSide"]), ("b", "r"))
        self.assertFalse(pvp_rooms.resign_room(self.room_id, self.host_token, game_id=1)["ok"])

        self.assertTrue(pvp_rooms.resign_room(self.room_id, self.guest_token, game_id=2)["ok"])
        kept = self.offer(self.guest_token, False, 2, "keep")
        result = pvp_rooms.rematch_room(self.room_id, self.host_token, "accept", offer_id=kept)
        self.assertEqual(result["room"]["gameId"], 3)
        self.assertEqual((result["room"]["hostSide"], result["room"]["guestSide"]), ("b", "r"))


if __name__ == "__main__":
    unittest.main()
