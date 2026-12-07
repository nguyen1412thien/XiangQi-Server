"""Async WebSocket & HTTP integration tests for XiangQi-Server."""

import asyncio
import json
import os
import tempfile
import unittest

from aiohttp.test_utils import TestClient, TestServer

from app.config import Settings
from app.main import create_app


class WebSocketIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = Settings(
            port=0,
            enable_discovery=False,
            data_dir=self.tmp.name,
            json_path=os.path.join(self.tmp.name, "current-game.json"),
            md_path=os.path.join(self.tmp.name, "current-game.md"),
            saves_dir=os.path.join(self.tmp.name, "saved_games"),
            max_rooms=50,
            max_connections_per_room=5,
            max_ws_msg_bytes=4096,
            max_http_body_bytes=4096,
            start_countdown_ms=0,
            rematch_ttl_ms=150,
            room_waiting_ttl_sec=0.15,
            room_finished_ttl_sec=0.15,
            reaper_interval_sec=0.05,
            log_level="WARNING",
        )
        self.app = create_app(self.settings)
        self.server = TestServer(self.app)
        self.client = TestClient(self.server)
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.tmp.cleanup()

    async def _recv_until(self, ws, target_type: str, timeout: float = 2.0):
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError(f"Timed out waiting for {target_type}")
            msg = await ws.receive_json(timeout=remaining)
            if msg.get("type") == target_type:
                return msg

    async def test_full_pvp_game_flow_and_rematch_over_ws(self):
        ws_host = await self.client.ws_connect("/ws")
        ws_guest = await self.client.ws_connect("/ws")
        try:
            # 1. Host creates room
            await ws_host.send_json({"type": "room.create", "requestId": "c1", "hostSide": "r", "gameTimeSec": 60, "moveTimeoutSec": 30})
            ack = await self._recv_until(ws_host, "ack")
            room_id = ack["roomId"]
            host_token = ack["playerToken"]
            snap = await self._recv_until(ws_host, "room.snapshot")
            self.assertEqual(snap["status"], "waiting")

            # 2. Guest joins -> both get playing snapshot
            await ws_guest.send_json({"type": "room.join", "requestId": "j1", "roomId": room_id})
            guest_ack = await self._recv_until(ws_guest, "ack")
            guest_token = guest_ack["playerToken"]
            guest_snap = await self._recv_until(ws_guest, "room.snapshot")
            self.assertEqual(guest_snap["status"], "playing")
            host_playing = await self._recv_until(ws_host, "room.snapshot")
            self.assertEqual(host_playing["status"], "playing")

            # 3. Host plays C2=5 (7,7 -> 7,4)
            await ws_host.send_json({
                "type": "game.move",
                "requestId": "m1",
                "roomId": room_id,
                "gameId": 1,
                "move": {"fromR": 7, "fromC": 7, "toR": 7, "toC": 4},
            })
            moved = await self._recv_until(ws_guest, "game.moved")
            self.assertEqual(moved["notation"], "C2=5")
            self.assertEqual(moved["turn"], "b")

            # 4. Chat bounded & delta broadcast
            await ws_guest.send_json({"type": "chat.send", "requestId": "ch1", "roomId": room_id, "text": "Hay quá!"})
            chat_ev = await self._recv_until(ws_host, "chat.message")
            self.assertEqual(chat_ev["message"]["text"], "Hay quá!")

            # 5. Ping/pong
            await ws_host.send_json({"type": "ping", "clientNowMs": 12345})
            pong = await self._recv_until(ws_host, "pong")
            self.assertEqual(pong["clientNowMs"], 12345)

            # 6. Resign -> game.ended
            await ws_host.send_json({"type": "game.resign", "requestId": "r1", "roomId": room_id, "gameId": 1})
            ended = await self._recv_until(ws_guest, "game.ended")
            self.assertEqual(ended["endReason"], "resign")
            self.assertEqual(ended["winner"], "b")

            # 7. Rematch offer (idempotent) + accept with swapSides
            await ws_host.send_json({
                "type": "game.rematch",
                "requestId": "rem-1",
                "roomId": room_id,
                "action": "offer",
                "gameId": 1,
                "swapSides": True,
            })
            await self._recv_until(ws_host, "game.rematch_updated")
            rem_ev = await self._recv_until(ws_guest, "game.rematch_updated")
            offer_id = rem_ev["rematchOffer"]["id"]

            await ws_guest.send_json({
                "type": "game.rematch",
                "requestId": "rem-acc",
                "roomId": room_id,
                "action": "accept",
                "offerId": offer_id,
            })
            rem_acc = await self._recv_until(ws_host, "game.rematch_updated")
            self.assertEqual(rem_acc["rematchResult"]["status"], "accepted")
            self.assertEqual(rem_acc["newGame"]["gameId"], 2)
            self.assertEqual(rem_acc["newGame"]["hostSide"], "b")
            self.assertEqual(rem_acc["newGame"]["guestSide"], "r")

            # 8. Health & read-only room endpoint
            health = await (await self.client.get("/health")).json()
            self.assertEqual(health["activeRooms"], 1)
            self.assertEqual(health["activeWsConnections"], 2)

            summary = await (await self.client.get(f"/api/rooms/{room_id}")).json()
            self.assertTrue(summary["ok"])
            self.assertEqual(summary["room"]["gameId"], 2)
            self.assertNotIn("board", summary["room"])
        finally:
            await ws_host.close()
            await ws_guest.close()

    async def test_auto_move_timeout_and_rematch_expiry(self):
        ws_host = await self.client.ws_connect("/ws")
        ws_guest = await self.client.ws_connect("/ws")
        try:
            await ws_host.send_json({"type": "room.create", "requestId": "c1", "hostSide": "r", "gameTimeSec": 60, "moveTimeoutSec": 1})
            ack = await self._recv_until(ws_host, "ack")
            room_id = ack["roomId"]

            await ws_guest.send_json({"type": "room.join", "requestId": "j1", "roomId": room_id})
            await self._recv_until(ws_guest, "room.snapshot")

            # Wait without moving: central scheduler should fire timeout_move automatically
            ended = await self._recv_until(ws_host, "game.ended", timeout=2.5)
            self.assertEqual(ended["endReason"], "timeout_move")
            self.assertEqual(ended["winner"], "b")

            # Offer rematch -> let REMATCH_TTL_MS=150ms expire automatically
            await ws_host.send_json({
                "type": "game.rematch",
                "requestId": "rem-exp",
                "roomId": room_id,
                "action": "offer",
                "gameId": 1,
                "swapSides": False,
            })
            await self._recv_until(ws_host, "game.rematch_updated")
            await self._recv_until(ws_guest, "game.rematch_updated")
            expired_ev = await self._recv_until(ws_guest, "game.rematch_updated", timeout=1.5)
            self.assertEqual(expired_ev["rematchResult"]["status"], "expired")
        finally:
            await ws_host.close()
            await ws_guest.close()

    async def test_disconnect_reconnect_and_ttl_reaper(self):
        ws_host = await self.client.ws_connect("/ws")
        ws_guest = await self.client.ws_connect("/ws")
        await ws_host.send_json({"type": "room.create", "requestId": "c1"})
        ack = await self._recv_until(ws_host, "ack")
        room_id = ack["roomId"]
        host_token = ack["playerToken"]

        await ws_guest.send_json({"type": "room.join", "requestId": "j1", "roomId": room_id})
        await self._recv_until(ws_guest, "room.snapshot")

        # Host disconnects -> guest receives presence online=False
        await ws_host.close()
        pres_off = await self._recv_until(ws_guest, "player.presence")
        self.assertEqual(pres_off["seat"], "host")
        self.assertFalse(pres_off["online"])

        # Host reconnects via query params
        ws_host2 = await self.client.ws_connect(f"/ws?roomId={room_id}&playerToken={host_token}")
        snap2 = await self._recv_until(ws_host2, "room.snapshot")
        self.assertEqual(snap2["role"], "host")
        pres_on = await self._recv_until(ws_guest, "player.presence")
        self.assertEqual(pres_on["seat"], "host")
        self.assertTrue(pres_on["online"])

        await ws_host2.close()
        await ws_guest.close()

        # Test waiting room TTL reaper
        res = await (await self.client.post("/api/rooms", json={"hostSide": "r"})).json()
        waiting_id = res["roomId"]
        await asyncio.sleep(0.3)
        r = await self.client.get(f"/api/rooms/{waiting_id}")
        self.assertEqual(r.status, 404)

    async def test_http_body_limit_and_save_security(self):
        # 1. HTTP body size limit (max_http_body_bytes = 4096)
        big_payload = json.dumps({"data": "x" * 6000})
        resp = await self.client.post("/api/saves", data=big_payload, headers={"Content-Type": "application/json"})
        self.assertEqual(resp.status, 413)

        # 2. Path traversal blocked on POST /api/saves & DELETE /api/saves
        resp2 = await self.client.post("/api/saves", json={"id": "../evil"})
        self.assertEqual(resp2.status, 400)

    async def test_player_display_names_rematch_swap_and_time_controls(self):
        # 1. HTTP create & join with playerName + extended time controls
        create_resp = await self.client.post("/api/rooms", json={
            "hostSide": "r",
            "gameTimeSec": 180,
            "moveTimeoutSec": 15,
            "playerName": "  Minh  ",
        })
        create_data = await create_resp.json()
        self.assertTrue(create_data["ok"])
        room_id = create_data["roomId"]
        host_token = create_data["playerToken"]
        self.assertEqual(create_data["room"]["hostName"], "Minh")
        self.assertEqual(create_data["room"]["redName"], "Minh")
        self.assertIsNone(create_data["room"]["blackName"])
        self.assertEqual(create_data["room"]["gameTimeSec"], 180)
        self.assertEqual(create_data["room"]["moveTimeoutSec"], 15)

        join_resp = await self.client.post(f"/api/rooms/{room_id}/join", json={
            "playerName": "  Nam  ",
        })
        join_data = await join_resp.json()
        self.assertTrue(join_data["ok"])
        guest_token = join_data["playerToken"]
        self.assertEqual(join_data["room"]["hostName"], "Minh")
        self.assertEqual(join_data["room"]["guestName"], "Nam")
        self.assertEqual(join_data["room"]["redName"], "Minh")
        self.assertEqual(join_data["room"]["blackName"], "Nam")

        # 2. Chat includes senderName and rematch with swapSides swaps redName/blackName
        ws_host = await self.client.ws_connect(f"/ws?roomId={room_id}&playerToken={host_token}")
        ws_guest = await self.client.ws_connect(f"/ws?roomId={room_id}&playerToken={guest_token}")
        await self._recv_until(ws_host, "room.snapshot")
        await self._recv_until(ws_guest, "room.snapshot")

        await ws_host.send_json({"type": "chat.send", "requestId": "ch1", "text": "Chào bạn"})
        chat_ev = await self._recv_until(ws_guest, "chat.message")
        self.assertEqual(chat_ev["message"]["senderName"], "Minh")

        await ws_host.send_json({"type": "game.resign", "requestId": "res1", "gameId": 1})
        await self._recv_until(ws_host, "game.ended")
        await self._recv_until(ws_guest, "game.ended")

        await ws_host.send_json({
            "type": "game.rematch",
            "requestId": "rem1",
            "roomId": room_id,
            "action": "offer",
            "swapSides": True,
            "gameId": 1,
        })
        await self._recv_until(ws_host, "game.rematch_updated")
        offer_ev = await self._recv_until(ws_guest, "game.rematch_updated")
        offer_id = offer_ev["rematchOffer"]["id"]

        await ws_guest.send_json({
            "type": "game.rematch",
            "requestId": "rem2",
            "roomId": room_id,
            "action": "accept",
            "offerId": offer_id,
        })
        rem_acc = await self._recv_until(ws_host, "game.rematch_updated")
        self.assertEqual(rem_acc["rematchResult"]["status"], "accepted")

        summary = await (await self.client.get(f"/api/rooms/{room_id}")).json()
        self.assertEqual(summary["room"]["redName"], "Nam")
        self.assertEqual(summary["room"]["blackName"], "Minh")

        await ws_host.close()
        await ws_guest.close()

        # 3. Backward compatibility: create/join without playerName
        legacy_resp = await self.client.post("/api/rooms", json={
            "hostSide": "b",
            "gameTimeSec": 1800,
            "moveTimeoutSec": 90,
        })
        legacy_data = await legacy_resp.json()
        self.assertTrue(legacy_data["ok"])
        self.assertIsNone(legacy_data["room"]["hostName"])
        self.assertIsNone(legacy_data["room"]["blackName"])
        self.assertEqual(legacy_data["room"]["gameTimeSec"], 1800)
        self.assertEqual(legacy_data["room"]["moveTimeoutSec"], 90)

    async def test_http_join_publishes_snapshot_to_host_ws(self):
        create_resp = await self.client.post("/api/rooms", json={
            "hostSide": "r",
            "gameTimeSec": 600,
            "moveTimeoutSec": 60,
            "playerName": "HostA",
        })
        create_data = await create_resp.json()
        self.assertTrue(create_data["ok"])
        room_id = create_data["roomId"]
        host_token = create_data["playerToken"]

        ws_host = await self.client.ws_connect("/ws")
        try:
            await ws_host.send_json({
                "type": "room.join",
                "requestId": "h-join",
                "roomId": room_id,
                "playerToken": host_token,
            })
            snap_wait = await self._recv_until(ws_host, "room.snapshot")
            self.assertEqual(snap_wait["status"], "waiting")

            join_resp = await self.client.post(f"/api/rooms/{room_id}/join", json={
                "playerName": "GuestB",
            })
            join_data = await join_resp.json()
            self.assertTrue(join_data["ok"])

            snap_play = await self._recv_until(ws_host, "room.snapshot")
            self.assertEqual(snap_play["status"], "playing")
            self.assertEqual(snap_play["guestName"], "GuestB")
            self.assertEqual(snap_play["redName"], "HostA")
            self.assertEqual(snap_play["blackName"], "GuestB")
        finally:
            await ws_host.close()

    async def test_pvp_start_countdown_blocks_moves_until_playing(self):
        countdown_settings = Settings(
            port=0,
            enable_discovery=False,
            data_dir=self.tmp.name,
            json_path=os.path.join(self.tmp.name, "current-game-cd.json"),
            md_path=os.path.join(self.tmp.name, "current-game-cd.md"),
            saves_dir=os.path.join(self.tmp.name, "saved_games"),
            max_rooms=50,
            max_connections_per_room=5,
            max_ws_msg_bytes=4096,
            max_http_body_bytes=4096,
            start_countdown_ms=250,
            rematch_ttl_ms=150,
            room_waiting_ttl_sec=0.5,
            room_finished_ttl_sec=0.5,
            reaper_interval_sec=0.05,
            log_level="WARNING",
        )
        cd_app = create_app(countdown_settings)
        cd_server = TestServer(cd_app)
        cd_client = TestClient(cd_server)
        await cd_client.start_server()
        ws_host = await cd_client.ws_connect("/ws")
        ws_guest = await cd_client.ws_connect("/ws")
        try:
            await ws_host.send_json({"type": "room.create", "requestId": "c1", "hostSide": "r", "gameTimeSec": 60, "moveTimeoutSec": 30})
            ack = await self._recv_until(ws_host, "ack")
            room_id = ack["roomId"]
            snap = await self._recv_until(ws_host, "room.snapshot")
            self.assertEqual(snap["status"], "waiting")

            await ws_guest.send_json({"type": "room.join", "requestId": "j1", "roomId": room_id})
            await self._recv_until(ws_guest, "ack")
            guest_cd = await self._recv_until(ws_guest, "room.snapshot")
            host_cd = await self._recv_until(ws_host, "room.snapshot")
            self.assertEqual(guest_cd["status"], "countdown")
            self.assertEqual(host_cd["status"], "countdown")
            self.assertGreater(guest_cd["countdownRemainingMs"], 0)
            self.assertIsNotNone(guest_cd["countdownEndsAtMs"])
            self.assertGreater(host_cd["countdownRemainingMs"], 0)
            self.assertIsNotNone(host_cd["countdownEndsAtMs"])

            await ws_host.send_json({
                "type": "game.move",
                "requestId": "m-early",
                "roomId": room_id,
                "gameId": 1,
                "move": {"fromR": 7, "fromC": 7, "toR": 7, "toC": 4},
            })
            err = await self._recv_until(ws_host, "error")
            self.assertEqual(err["code"], "GAME_NOT_PLAYING")

            host_play = await self._recv_until(ws_host, "room.snapshot", timeout=2.0)
            guest_play = await self._recv_until(ws_guest, "room.snapshot", timeout=2.0)
            self.assertEqual(host_play["status"], "playing")
            self.assertIsNone(host_play["countdownEndsAtMs"])
            self.assertEqual(host_play["countdownRemainingMs"], 0)
            self.assertEqual(guest_play["status"], "playing")
            self.assertIsNone(guest_play["countdownEndsAtMs"])
            self.assertEqual(guest_play["countdownRemainingMs"], 0)

            await ws_host.send_json({
                "type": "game.move",
                "requestId": "m-ok",
                "roomId": room_id,
                "gameId": 1,
                "move": {"fromR": 7, "fromC": 7, "toR": 7, "toC": 4},
            })
            moved = await self._recv_until(ws_guest, "game.moved")
            self.assertEqual(moved["notation"], "C2=5")

            # Rematch also triggers countdown when start_countdown_ms > 0
            await ws_host.send_json({"type": "game.resign", "requestId": "res-cd", "roomId": room_id, "gameId": 1})
            await self._recv_until(ws_host, "game.ended")
            await self._recv_until(ws_guest, "game.ended")

            await ws_host.send_json({
                "type": "game.rematch",
                "requestId": "rem-cd-1",
                "roomId": room_id,
                "action": "offer",
                "swapSides": False,
                "gameId": 1,
            })
            await self._recv_until(ws_host, "game.rematch_updated")
            offer_ev = await self._recv_until(ws_guest, "game.rematch_updated")
            offer_id = offer_ev["rematchOffer"]["id"]

            await ws_guest.send_json({
                "type": "game.rematch",
                "requestId": "rem-cd-2",
                "roomId": room_id,
                "action": "accept",
                "offerId": offer_id,
            })
            rem_host = await self._recv_until(ws_host, "game.rematch_updated")
            rem_guest = await self._recv_until(ws_guest, "game.rematch_updated")
            self.assertEqual(rem_host["newGame"]["status"], "countdown")
            self.assertGreater(rem_host["newGame"]["countdownRemainingMs"], 0)
            self.assertEqual(rem_guest["newGame"]["status"], "countdown")

            await ws_host.send_json({
                "type": "game.move",
                "requestId": "m-rem-early",
                "roomId": room_id,
                "gameId": 2,
                "move": {"fromR": 7, "fromC": 7, "toR": 7, "toC": 4},
            })
            err2 = await self._recv_until(ws_host, "error")
            self.assertEqual(err2["code"], "GAME_NOT_PLAYING")

            host_play2 = await self._recv_until(ws_host, "room.snapshot", timeout=2.0)
            self.assertEqual(host_play2["status"], "playing")
            self.assertEqual(host_play2["gameId"], 2)
        finally:
            await ws_host.close()
            await ws_guest.close()
            await cd_client.close()


if __name__ == "__main__":
    unittest.main()
