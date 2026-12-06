# XiangQi-Server WebSocket Protocol Specification

Tài liệu này mô tả giao thức **Authoritative WebSocket** của `XiangQi-Server`, dùng chung cho 3 client (Web, Mobile, Desktop) thay thế cho cơ chế SSE + HTTP POST rời rạc trước đây.

---

## 1. Kết nối & Vòng đời WebSocket

- **Endpoint**: `ws://<host>:<port>/ws` hoặc `wss://<host>/ws` (Render).
- **Alias**: `ws://<host>:<port>/ws/rooms/{roomId}` (hỗ trợ auto-join nếu kèm `?playerToken=...&asSpectator=false`).
- **Auto-join qua Query String**:
  - `GET /ws?roomId=ABC123` (join làm `guest`)
  - `GET /ws?roomId=ABC123&playerToken=<token>` (reconnect `host` hoặc `guest`)
  - `GET /ws?roomId=ABC123&asSpectator=true` (xem trận đấu)
- **Heartbeat**: Server tự gửi WebSocket Ping frame mỗi `WS_HEARTBEAT_SEC` (mặc định `20s`). Client cũng có thể gửi JSON `{"type": "ping", "clientNowMs": ...}` để đo RTT và đồng bộ đồng hồ.
- **Giới hạn kích thước message**: `MAX_WS_MSG_BYTES = 65536` (64 KB).

---

## 2. Cấu trúc Envelope

### Client → Server
```json
{
  "type": "<message_type>",
  "requestId": "req-123",
  "roomId": "ABC123",
  "gameId": 1
}
```
- `type` *(bắt buộc)*: tên lệnh.
- `requestId` *(khuyến nghị)*: chuỗi định danh phía client để nhận `ack`/`error` và đảm bảo **idempotency** cho `game.rematch`.
- `roomId` *(tùy chọn nếu socket đã join phòng)*: mã phòng 6 ký tự.

### Server → Client
1. **ACK (trả riêng cho caller khi có `requestId`)**:
```json
{
  "type": "ack",
  "requestId": "req-123",
  "ok": true,
  "version": 5,
  "serverNowMs": 1733500000000
}
```
2. **Error (trả riêng cho caller)**:
```json
{
  "type": "error",
  "requestId": "req-123",
  "code": "ILLEGAL_MOVE",
  "message": "Nước đi không hợp lệ.",
  "serverNowMs": 1733500000000
}
```
3. **Broadcast Events** (`room.snapshot`, `game.moved`, `game.ended`, `game.draw_updated`, `game.rematch_updated`, `chat.message`, `player.presence`): gửi cho toàn bộ kết nối trong phòng.

---

## 3. Chi tiết Message Client → Server

### 3.1. `room.create`
```json
{
  "type": "room.create",
  "requestId": "req-1",
  "hostSide": "r",
  "gameTimeSec": 600,
  "moveTimeoutSec": 60
}
```
- `hostSide`: `"r"` | `"b"` | `"random"`.
- `gameTimeSec` / `moveTimeoutSec`: số giây hoặc `"random"`.
- Server trả `ack` (gồm `roomId`, `playerToken`, `side`, `role`) và gửi `room.snapshot`.

### 3.2. `room.join` (Join mới / Reconnect / Spectator)
```json
{
  "type": "room.join",
  "requestId": "req-2",
  "roomId": "ABC123",
  "playerToken": "<optional-token>",
  "asSpectator": false
}
```
- Nếu `playerToken` khớp `hostToken` hoặc `guestToken` → **reconnect** về đúng ghế cũ và nhận lại `room.snapshot`.
- Nếu phòng đang `waiting` và chưa có `guest` → gán `guestToken`, chuyển trạng thái sang `playing`, khởi động đồng hồ trung tâm, và broadcast `room.snapshot` + `player.presence`.

### 3.3. `game.move`
```json
{
  "type": "game.move",
  "requestId": "req-3",
  "roomId": "ABC123",
  "gameId": 1,
  "move": { "fromR": 9, "fromC": 1, "toR": 7, "toC": 2 }
}
```
- Server kiểm tra lượt, luật Cờ Tướng, cập nhật đồng hồ và kiểm tra chiếu bí / hết nước / lặp thế 3 lần.
- Broadcast delta `game.moved` (và `game.ended` nếu kết thúc ván).

### 3.4. `game.resign`
```json
{
  "type": "game.resign",
  "requestId": "req-4",
  "roomId": "ABC123",
  "gameId": 1
}
```
- Broadcast `game.ended` với `endReason: "resign"`.

### 3.5. `game.draw_offer` & `game.draw_respond`
```json
{ "type": "game.draw_offer", "requestId": "req-5", "roomId": "ABC123", "gameId": 1 }
{ "type": "game.draw_respond", "requestId": "req-6", "roomId": "ABC123", "gameId": 1, "accept": true }
```
- Broadcast `game.draw_updated`. Nếu `accept: true` → broadcast thêm `game.ended` (`endReason: "draw"`, `winner: null`).

### 3.6. `game.rematch`
```json
{
  "type": "game.rematch",
  "requestId": "req-7",
  "roomId": "ABC123",
  "action": "offer",
  "gameId": 1,
  "swapSides": true
}
```
- `action`: `"offer"` | `"accept"` | `"decline"` | `"cancel"`.
- Khi `accept`/`decline`/`cancel`: bắt buộc truyền `offerId`.
- Idempotency: `(seat, requestId)` trùng sẽ trả kết quả cũ mà không tạo offer mới. TTL mặc định `REMATCH_TTL_MS = 30000`.
- Broadcast `game.rematch_updated`. Khi `accept`, payload có thêm object `newGame` chứa `gameId` mới, `hostSide`, `guestSide`, `board` mới và đồng hồ đã reset.

### 3.7. `chat.send` & `ping`
```json
{ "type": "chat.send", "requestId": "req-8", "roomId": "ABC123", "text": "Chào bạn!" }
{ "type": "ping", "clientNowMs": 1733500000000 }
```
- `chat.send` broadcast `chat.message` (tối đa 400 ký tự, server giữ 80 tin gần nhất).
- `ping` trả về `{"type": "pong", "serverNowMs": ..., "clientNowMs": ...}`.

---

## 4. Chi tiết Events Server → Client

### 4.1. `room.snapshot`
Gửi khi join, reconnect, hoặc khi guest vừa vào làm trận đấu bắt đầu (`waiting` → `playing`):
```json
{
  "type": "room.snapshot",
  "roomId": "ABC123",
  "role": "host",
  "side": "r",
  "playerToken": "...",
  "status": "playing",
  "hostSide": "r",
  "guestSide": "b",
  "playersJoined": 2,
  "gameTimeSec": 600,
  "moveTimeoutSec": 60,
  "redTimeLeft": 600.0,
  "blackTimeLeft": 600.0,
  "moveTimeLeft": 60.0,
  "redTimeLeftMs": 600000,
  "blackTimeLeftMs": 600000,
  "moveTimeLeftMs": 60000,
  "turn": "r",
  "board": [[...]],
  "moves": [],
  "chat": [],
  "winner": null,
  "endReason": null,
  "drawOffer": null,
  "gameId": 1,
  "rematchOffer": null,
  "rematchResult": null,
  "presence": { "hostOnline": true, "guestOnline": true },
  "version": 2,
  "serverNowMs": 1733500000000
}
```

### 4.2. Delta Events
- **`game.moved`**:
  `{ type, roomId, gameId, version, serverNowMs, move, side, notation, captured, inCheck, turn, redTimeLeftMs, blackTimeLeftMs, moveTimeLeftMs, drawOffer }`
- **`game.ended`**:
  `{ type, roomId, gameId, version, serverNowMs, winner, endReason, repetitionReason, redTimeLeftMs, blackTimeLeftMs, moveTimeLeftMs }`
  - `endReason`: `"checkmate"` | `"stalemate"` | `"resign"` | `"draw"` | `"draw_repetition"` | `"perpetual"` | `"timeout_game"` | `"timeout_move"`.
- **`game.draw_updated`**:
  `{ type, roomId, gameId, version, serverNowMs, drawOffer }`
- **`game.rematch_updated`**:
  `{ type, roomId, gameId, version, serverNowMs, rematchOffer, rematchResult, newGame? }`
- **`chat.message`**:
  `{ type, roomId, version, serverNowMs, message: { id, side, fromSeat, text, ts } }`
- **`player.presence`**:
  `{ type, roomId, version, serverNowMs, seat, online, playersJoined }`

---

## 5. Đồng bộ Đồng hồ & Flow Reconnect

### Đồng bộ đồng hồ phía Client
Server **không** đẩy tick mỗi 1 giây. Khi nhận `room.snapshot` hoặc `game.moved`:
1. Tính `elapsedMs = max(0, estimatedServerNowMs - event.serverNowMs)`.
2. Nếu `status === "playing"`:
   - `activeTimeLeftMs = max(0, baseTimeLeftMs - elapsedMs)` (với bên đang tới lượt `turn`).
   - `moveTimeLeftMs = max(0, event.moveTimeLeftMs - elapsedMs)`.
3. Khi hết giờ, server tự động phát `game.ended` (`timeout_game` hoặc `timeout_move`) từ central scheduler.

### Flow Reconnect
1. Lưu `roomId` và `playerToken` ở client (localStorage / memory).
2. Khi WebSocket rớt (`onclose`), client dùng exponential backoff (1s, 2s, 4s...) mở lại `/ws`.
3. Gửi `{"type": "room.join", "roomId": "...", "playerToken": "..."}`.
4. Server trả `room.snapshot` mới nhất và phát `player.presence` (`online: true`) cho đối thủ.

---

## 6. Mã lỗi (`error.code`)

| Code | Ý nghĩa |
| :--- | :--- |
| `BAD_REQUEST` | JSON sai định dạng, thiếu tham số hoặc `action` không hợp lệ |
| `PAYLOAD_TOO_LARGE` | Vượt quá `MAX_WS_MSG_BYTES` |
| `ROOM_NOT_FOUND` | Phòng không tồn tại hoặc đã bị thu hồi theo TTL |
| `ROOM_FULL` | Phòng đã đủ 2 người chơi hoặc đạt `MAX_CONNECTIONS_PER_ROOM` |
| `ROOM_LIMIT_REACHED` | Server đạt giới hạn `MAX_ROOMS` |
| `UNAUTHORIZED` | Sai `playerToken` hoặc không có quyền thực hiện lệnh |
| `WRONG_GAME_ID` | Lệnh thuộc `gameId` cũ |
| `GAME_NOT_PLAYING` | Ván đấu chưa bắt đầu hoặc đã kết thúc |
| `NOT_YOUR_TURN` | Chưa tới lượt của bạn |
| `ILLEGAL_MOVE` | Nước đi vi phạm luật Cờ Tướng |
| `DRAW_ALREADY_OFFERED` | Đã có lời mời hòa đang chờ |
| `DRAW_EXPIRED` | Lời mời hòa không còn hiệu lực |
| `REMATCH_NOT_ALLOWED` | Chỉ mời rematch được khi ván đã kết thúc và đủ 2 người |
| `REMATCH_ALREADY_PENDING` | Đã có lời mời rematch đang chờ |
| `REMATCH_EXPIRED` | Lời mời rematch đã hết hạn hoặc bị hủy |

---

## 7. Bảng ánh xạ từ REST/SSE cũ sang WebSocket mới

| API Cũ (Đã loại bỏ) | Giao thức Mới (WebSocket `/ws`) |
| :--- | :--- |
| `GET /api/rooms/{id}/events` (SSE) | Kết nối `WS /ws` + nhận `room.snapshot` & delta events |
| `POST /api/rooms` | Giữ `POST /api/rooms` (tùy chọn) hoặc gửi `room.create` qua WS |
| `GET /api/rooms/{id}` | Giữ `GET /api/rooms/{id}` (trả summary nhẹ để preview/check phòng) |
| `POST /api/rooms/{id}/join` | `{"type": "room.join", "roomId": "...", "playerToken": "..."}` |
| `POST /api/rooms/{id}/move` | `{"type": "game.move", "roomId": "...", "gameId": 1, "move": {...}}` |
| `POST /api/rooms/{id}/chat` | `{"type": "chat.send", "roomId": "...", "text": "..."}` |
| `POST /api/rooms/{id}/resign` | `{"type": "game.resign", "roomId": "...", "gameId": 1}` |
| `POST /api/rooms/{id}/draw` | `{"type": "game.draw_offer"}` / `{"type": "game.draw_respond", "accept": ...}` |
| `POST /api/rooms/{id}/rematch` | `{"type": "game.rematch", "action": "...", ...}` |
