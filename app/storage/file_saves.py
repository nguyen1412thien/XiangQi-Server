"""File-based SaveStore with strict save_id sanitization, atomic writes, and metadata caching."""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime
from typing import Any, Dict, List, Optional

_SAFE_SAVE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def sanitize_save_id(raw_id: Any) -> str:
    if not isinstance(raw_id, str) or not _SAFE_SAVE_ID_RE.match(raw_id):
        raise ValueError("Invalid save_id: only 1-64 alphanumeric, '-' and '_' characters are allowed.")
    return raw_id


def atomic_write_text(path: str, content: str) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp-", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        raise


def write_markdown_summary(data: Dict[str, Any]) -> str:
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


class FileSaveStore:
    def __init__(self, saves_dir: str, json_path: str, md_path: str) -> None:
        self._saves_dir = os.path.realpath(saves_dir)
        self._json_path = json_path
        self._md_path = md_path
        os.makedirs(self._saves_dir, exist_ok=True)
        self._cache: Optional[List[Dict[str, Any]]] = None

    def _resolve_save_path(self, save_id: str) -> str:
        safe_id = sanitize_save_id(save_id)
        candidate = os.path.realpath(os.path.join(self._saves_dir, f"{safe_id}.json"))
        if os.path.dirname(candidate) != self._saves_dir:
            raise ValueError("Invalid save_id path.")
        return candidate

    def _build_entry(self, save_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": save_id,
            "name": data.get("name", save_id),
            "updatedAt": data.get("updatedAt", ""),
            "opening": data.get("opening", ""),
            "moveCount": len(data.get("moves", [])),
            "data": data,
        }

    def list_saves(self) -> List[Dict[str, Any]]:
        if self._cache is not None:
            return list(self._cache)

        items: List[Dict[str, Any]] = []
        if os.path.isdir(self._saves_dir):
            for fname in sorted(os.listdir(self._saves_dir), reverse=True):
                if not fname.endswith(".json"):
                    continue
                save_id = fname[:-5]
                if not _SAFE_SAVE_ID_RE.match(save_id):
                    continue
                fpath = os.path.join(self._saves_dir, fname)
                try:
                    with open(fpath, "r", encoding="utf-8") as f:
                        d = json.load(f)
                    items.append(self._build_entry(save_id, d))
                except Exception:
                    pass
        self._cache = items
        return list(items)

    def save_game(self, data: Dict[str, Any]) -> str:
        raw_id = data.get("id")
        save_id = sanitize_save_id(raw_id) if raw_id else datetime.now().strftime("%Y%m%d-%H%M%S")
        data["id"] = save_id
        data["updatedAt"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        fpath = self._resolve_save_path(save_id)
        atomic_write_text(fpath, json.dumps(data, ensure_ascii=False, indent=2))

        if self._cache is not None:
            entry = self._build_entry(save_id, data)
            self._cache = [item for item in self._cache if item["id"] != save_id]
            self._cache.insert(0, entry)
            self._cache.sort(key=lambda item: item["id"], reverse=True)
        return save_id

    def delete_save(self, save_id: str) -> bool:
        fpath = self._resolve_save_path(save_id)
        existed = os.path.exists(fpath)
        if existed:
            os.remove(fpath)
        if self._cache is not None:
            self._cache = [item for item in self._cache if item["id"] != save_id]
        return existed

    def read_current_state(self) -> bytes:
        if os.path.exists(self._json_path):
            with open(self._json_path, "r", encoding="utf-8") as f:
                return f.read().encode("utf-8")
        return b"{}"

    def write_current_state(self, data: Dict[str, Any]) -> None:
        data["updatedAt"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        atomic_write_text(self._json_path, json.dumps(data, ensure_ascii=False, indent=2))
        atomic_write_text(self._md_path, write_markdown_summary(data))
