#!/usr/bin/env python3
"""Server Cờ Tướng: phục vụ file tĩnh và tự động lưu biên bản + lịch sử chat."""

import json
import os
import socket
import threading
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import pvp_rooms

SERVER_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SERVER_DIR)
WEB_DIR = os.path.join(ROOT_DIR, "web")
DATA_DIR = os.path.join(ROOT_DIR, "data")
JSON_PATH = os.path.join(DATA_DIR, "current-game.json")
MD_PATH = os.path.join(DATA_DIR, "current-game.md")
SAVES_DIR = os.path.join(DATA_DIR, "saved_games")
PORT = int(os.environ.get("PORT", "8000"))
DISCOVERY_PORT = int(os.environ.get("DISCOVERY_PORT", "8001"))
os.makedirs(SAVES_DIR, exist_ok=True)


def get_lan_ips() -> list[str]:
    ips: list[str] = []

    def add_ip(ip: str):
        if ip and not ip.startswith("127.") and ip not in ips:
            ips.append(ip)

    # Primary outbound interface IP (no actual packet sent)
    for target in (("10.255.255.255", 1), ("8.8.8.8", 80)):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(target)
                add_ip(s.getsockname()[0])
                break
        except OSError:
            pass

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            add_ip(info[4][0])
    except OSError:
        pass

    return ips


def get_room_stats() -> dict:
    with pvp_rooms.ROOMS_LOCK:
        total = len(pvp_rooms.ROOMS)
        waiting = sum(1 for r in pvp_rooms.ROOMS.values() if r.get("status") == "waiting")
        playing = sum(1 for r in pvp_rooms.ROOMS.values() if r.get("status") == "playing")
    return {"total": total, "waiting": waiting, "playing": playing}


def build_server_info() -> dict:
    lan_ips = get_lan_ips()
    urls = [f"http://{ip}:{PORT}" for ip in lan_ips]
    return {
        "ok": True,
        "service": "XiangQi-Server",
        "port": PORT,
        "discoveryPort": DISCOVERY_PORT,
        "lanIps": lan_ips,
        "urls": urls,
        "rooms": get_room_stats(),
    }


def start_lan_discovery(discovery_port: int):
    def _loop():
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.bind(("0.0.0.0", discovery_port))
        except OSError as exc:
            print(f"[Discovery] Disabled (UDP port {discovery_port}: {exc})")
            return

        print(f"[Discovery] Listening on UDP :{discovery_port}")
        while True:
            try:
                data, addr = sock.recvfrom(1024)
                msg = data.decode("utf-8", errors="ignore").strip()
                if msg.startswith("XIANGQI_DISCOVER") or '"discover"' in msg:
                    payload = json.dumps(build_server_info(), ensure_ascii=False).encode("utf-8")
                    sock.sendto(payload, addr)
            except OSError:
                continue

    t = threading.Thread(target=_loop, name="lan-discovery", daemon=True)
    t.start()


def write_markdown_summary(data: dict) -> str:
    player_label = "Đỏ (đi trước)" if data.get("playerSide") == "r" else "Đen (đi sau)"
    level_map = {1: "Dễ", 2: "Trung bình", 3: "Khó"}
    ai_label = level_map.get(data.get("aiLevel"), str(data.get("aiLevel")))
    turn_label = "Đỏ" if data.get("turn") == "r" else "Đen"
    if data.get("gameOver"):
        reason = {
            "checkmate": "chiếu bí",
            "stalemate": "hết nước đi hợp lệ",
            "perpetual-check-or-chase": "lặp chiếu/đuổi liên tục",
            "perpetual": "lặp chiếu/đuổi liên tục",
            "repetition-draw": "hòa do lặp thế cờ",
            "draw_repetition": "hòa do lặp thế cờ",
            "resign": "đầu hàng",
        }.get(data.get("endReason"), "kết thúc")
        winner = data.get("winner")
        if winner == "r" or winner == "b":
            winner_label = "Đỏ" if winner == "r" else "Đen"
            status = f"{winner_label} thắng ({reason})"
        elif "winner" in data:
            status = f"Hòa ({reason})"
        else:
            status = "Đã kết thúc"
    else:
        status = f"Đang đánh (lượt {turn_label})"

    lines = [
        "# Ván Cờ Tướng Hiện Tại",
        "",
        f"- **Cập nhật lúc:** {data.get('updatedAt', '')}",
        f"- **Người chơi:** {player_label} | **AI:** {ai_label}",
        f"- **Thế khai cuộc:** {data.get('opening', 'Chưa xác định')}",
        f"- **Trạng thái:** {status}",
        f"- **FEN:** `{data.get('fen', '')}`",
        "",
        "## Biên bản nước đi",
        "",
    ]

    moves = data.get("moves", [])
    if not moves:
        lines.append("*(Chưa có nước đi nào)*")
    else:
        for i in range(0, len(moves), 2):
            num = i // 2 + 1
            r_m = moves[i]
            b_m = moves[i + 1] if i + 1 < len(moves) else None
            r_str = r_m["notation"]
            b_str = b_m["notation"] if b_m else ""
            lines.append(f"{num}. **{r_str}** {b_str}".rstrip())

    chat = data.get("chatHistory", [])
    if chat:
        lines.extend(["", "## Lịch sử Chat trên web", ""])
        for msg in chat:
            role = "Người chơi" if msg.get("role") == "user" else "HLV Web"
            lines.append(f"- **{role}:** {msg.get('text', '')}")

    return "\n".join(lines) + "\n"


class XiangqiHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=WEB_DIR, **kwargs)

    def end_headers(self):
        # Cho phép Web (local hoặc host riêng) gọi API sang XiangQi-Server
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        # Tránh trình duyệt (nhất là Safari) cache file HTML/CSS/JS cũ khi cập nhật
        path = urlparse(self.path).path
        if path in ("/", "/index.html") or path.endswith((".html", ".css", ".js")):
            self.send_header("Cache-Control", "no-store, must-revalidate")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send_json(self, code: int, obj: dict):
        payload = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_GET(self):
        parsed_path = urlparse(self.path).path

        if parsed_path == "/health":
            self._send_json(200, {"ok": True, "status": "healthy", "port": PORT, "rooms": get_room_stats()})
            return

        if parsed_path == "/api/server-info":
            self._send_json(200, build_server_info())
            return

        if parsed_path == "/" and not os.path.isfile(os.path.join(WEB_DIR, "index.html")):
            info = build_server_info()
            info["endpoints"] = ["/health", "/api/server-info", "/api/rooms", "/api/state", "/api/saves"]
            self._send_json(200, info)
            return

        if parsed_path.startswith("/api/rooms/"):
            parts = [p for p in parsed_path.split("/") if p]
            # /api/rooms/<id>/events -> SSE
            if len(parts) == 4 and parts[3] == "events":
                room_id = parts[2]
                room = pvp_rooms.get_room_object(room_id)
                if not room:
                    self._send_json(404, {"ok": False, "error": "Không tìm thấy phòng."})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                last_ver = -1
                try:
                    while True:
                        state = pvp_rooms.get_room_state(room_id)
                        if not state:
                            break
                        if state["version"] != last_ver or state["status"] == "playing":
                            last_ver = state["version"]
                            msg = f"data: {json.dumps(state, ensure_ascii=False)}\n\n".encode("utf-8")
                            self.wfile.write(msg)
                            self.wfile.flush()
                        with room["cond"]:
                            room["cond"].wait(timeout=1.0)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                return

            # /api/rooms/<id>
            if len(parts) == 3:
                state = pvp_rooms.get_room_state(parts[2])
                if not state:
                    self._send_json(404, {"ok": False, "error": "Không tìm thấy phòng."})
                    return
                self._send_json(200, {"ok": True, "room": state})
                return

        if parsed_path == "/api/state":
            if os.path.exists(JSON_PATH):
                with open(JSON_PATH, "r", encoding="utf-8") as f:
                    payload = f.read().encode("utf-8")
            else:
                payload = b"{}"
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        if self.path == "/api/saves":
            items = []
            for fname in sorted(os.listdir(SAVES_DIR), reverse=True):
                if not fname.endswith(".json"):
                    continue
                fpath = os.path.join(SAVES_DIR, fname)
                try:
                    with open(fpath, "r", encoding="utf-8") as f:
                        d = json.load(f)
                    items.append({
                        "id": fname[:-5],
                        "name": d.get("name", fname[:-5]),
                        "updatedAt": d.get("updatedAt", ""),
                        "opening": d.get("opening", ""),
                        "moveCount": len(d.get("moves", [])),
                        "data": d,
                    })
                except Exception:
                    pass
            payload = json.dumps(items, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        super().do_GET()

    def do_POST(self):
        parsed_path = urlparse(self.path).path

        if parsed_path == "/api/rooms":
            try:
                body = self._read_json_body()
                res = pvp_rooms.create_room(
                    host_side=body.get("hostSide", "r"),
                    game_time_sec=body.get("gameTimeSec", 600),
                    move_timeout_sec=body.get("moveTimeoutSec", 60),
                )
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if parsed_path.startswith("/api/rooms/"):
            parts = [p for p in parsed_path.split("/") if p]
            if len(parts) == 4:
                room_id, action = parts[2], parts[3]
                try:
                    body = self._read_json_body()
                    if action == "join":
                        res = pvp_rooms.join_room(room_id, body.get("playerToken"))
                    elif action == "move":
                        res = pvp_rooms.make_room_move(
                            room_id,
                            body.get("playerToken"),
                            body.get("move", {}),
                            body.get("notation", ""),
                            body.get("gameId"),
                        )
                    elif action == "chat":
                        res = pvp_rooms.add_room_chat(
                            room_id,
                            body.get("playerToken"),
                            body.get("text", ""),
                        )
                    elif action == "resign":
                        res = pvp_rooms.resign_room(room_id, body.get("playerToken"), body.get("gameId"))
                    elif action == "draw":
                        res = pvp_rooms.offer_room_draw(room_id, body.get("playerToken"),
                                                       body.get("accept") is True, body.get("decline") is True,
                                                       body.get("gameId"))
                    elif action == "rematch":
                        res = pvp_rooms.rematch_room(
                            room_id, body.get("playerToken"), body.get("action"),
                            swap_sides=body.get("swapSides"), game_id=body.get("gameId"),
                            offer_id=body.get("offerId"), request_id=body.get("requestId"),
                        )
                    else:
                        self._send_json(404, {"ok": False, "error": "Unknown room action"})
                        return
                    self._send_json(200 if res.get("ok") else 400, res)
                except Exception as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                return

        if parsed_path == "/api/sync":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
                data["updatedAt"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                with open(JSON_PATH, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
                with open(MD_PATH, "w", encoding="utf-8") as f:
                    f.write(write_markdown_summary(data))
                resp = b'{"ok":true}'
                self.send_response(200)
            except Exception as exc:
                resp = json.dumps({"ok": False, "error": str(exc)}).encode("utf-8")
                self.send_response(400)

            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)
            return

        if self.path == "/api/saves":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
                save_id = data.get("id") or datetime.now().strftime("%Y%m%d-%H%M%S")
                data["id"] = save_id
                data["updatedAt"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                fpath = os.path.join(SAVES_DIR, f"{save_id}.json")
                with open(fpath, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
                resp = json.dumps({"ok": True, "id": save_id}).encode("utf-8")
                self.send_response(200)
            except Exception as exc:
                resp = json.dumps({"ok": False, "error": str(exc)}).encode("utf-8")
                self.send_response(400)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)
            return

        self.send_error(404, "Not Found")

    def do_DELETE(self):
        if self.path.startswith("/api/saves/"):
            save_id = os.path.basename(self.path[len("/api/saves/"):])
            fpath = os.path.join(SAVES_DIR, f"{save_id}.json")
            if os.path.exists(fpath):
                os.remove(fpath)
            resp = b'{"ok":true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)
            return
        self.send_error(404, "Not Found")

    def log_message(self, format, *args):
        # Giữ log gọn nhẹ
        pass


if __name__ == "__main__":
    start_lan_discovery(DISCOVERY_PORT)
    server = ThreadingHTTPServer(("0.0.0.0", PORT), XiangqiHandler)
    print(f"Xiangqi server running at http://localhost:{PORT}")
    for url in build_server_info()["urls"]:
        print(f"LAN URL: {url}")
    server.serve_forever()
