from __future__ import annotations

import json
import secrets
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

app = FastAPI()

app.mount("/static", StaticFiles(directory="static", html=True), name="static")


@app.get("/")
def index() -> FileResponse:
    return FileResponse("static/index.html")


@dataclass
class Player:
    ws: WebSocket
    name: str
    ready: bool = False
    color: Optional[str] = None


@dataclass
class Room:
    room_id: str
    players: Dict[str, Player] = field(default_factory=dict)
    spectators: Dict[str, Player] = field(default_factory=dict)
    started: bool = False
    turn: str = "B"
    board: List[List[int]] = field(default_factory=lambda: [[0 for _ in range(19)] for _ in range(19)])
    captures: Dict[str, int] = field(default_factory=lambda: {"B": 0, "W": 0})
    last_move_pass: bool = False
    prev_board: Optional[List[List[int]]] = None
    restart_votes: set = field(default_factory=set)

    def is_full(self) -> bool:
        return len(self.players) >= 2


rooms: Dict[str, Room] = {}


def make_room_id() -> str:
    return secrets.token_hex(3)


def serialize_room(room: Room) -> dict:
    return {
        "room_id": room.room_id,
        "players": [{"name": p.name, "ready": p.ready, "color": p.color} for p in room.players.values()],
        "spectators": [{"name": s.name} for s in room.spectators.values()],
        "started": room.started,
    }


async def send(ws: WebSocket, msg_type: str, payload: dict) -> None:
    await ws.send_text(json.dumps({"type": msg_type, "payload": payload}))


async def broadcast(room: Room, msg_type: str, payload: dict) -> None:
    for p in list(room.players.values()) + list(room.spectators.values()):
        await send(p.ws, msg_type, payload)

def in_bounds(r: int, c: int) -> bool:
    return 0 <= r < 19 and 0 <= c < 19


def neighbors(r: int, c: int):
    for dr, dc in [(-1, 0), (1, 0), (0, -1), (0, 1)]:
        nr, nc = r + dr, c + dc
        if in_bounds(nr, nc):
            yield nr, nc


def group_and_liberties(board: List[List[int]], r: int, c: int):
    color = board[r][c]
    stack = [(r, c)]
    group = set()
    libs = set()
    while stack:
        cr, cc = stack.pop()
        if (cr, cc) in group:
            continue
        group.add((cr, cc))
        for nr, nc in neighbors(cr, cc):
            if board[nr][nc] == 0:
                libs.add((nr, nc))
            elif board[nr][nc] == color and (nr, nc) not in group:
                stack.append((nr, nc))
    return group, libs


def copy_board(board: List[List[int]]) -> List[List[int]]:
    return [row[:] for row in board]


def compute_territory(board: List[List[int]]) -> Dict[str, int]:
    visited = [[False for _ in range(19)] for _ in range(19)]
    territory = {"B": 0, "W": 0}
    for r in range(19):
        for c in range(19):
            if board[r][c] != 0 or visited[r][c]:
                continue
            stack = [(r, c)]
            empties = []
            borders = set()
            while stack:
                cr, cc = stack.pop()
                if visited[cr][cc]:
                    continue
                visited[cr][cc] = True
                empties.append((cr, cc))
                for nr, nc in neighbors(cr, cc):
                    if board[nr][nc] == 0 and not visited[nr][nc]:
                        stack.append((nr, nc))
                    elif board[nr][nc] != 0:
                        borders.add(board[nr][nc])
            if len(borders) == 1:
                owner = "B" if 1 in borders else "W"
                territory[owner] += len(empties)
    return territory


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    current_room: Optional[Room] = None
    player_id = secrets.token_hex(4)
    player_name = f"P{player_id[:4]}"
    is_spectator = False

    try:
        while True:
            raw = await ws.receive_text()
            data = json.loads(raw)
            msg_type = data.get("type")
            payload = data.get("payload", {})

            if msg_type == "create_room":
                room_id = make_room_id()
                room = Room(room_id=room_id)
                rooms[room_id] = room
                current_room = room
                room.players[player_id] = Player(ws=ws, name=player_name)
                await send(ws, "room_created", serialize_room(room))

            elif msg_type == "join_room":
                room_id = payload.get("room_id")
                role = payload.get("role")
                room = rooms.get(room_id)
                if room is None:
                    await send(ws, "error", {"message": "房间不存在"})
                    continue
                current_room = room
                if role == "spectator" or room.is_full():
                    is_spectator = True
                    room.spectators[player_id] = Player(ws=ws, name=player_name)
                else:
                    room.players[player_id] = Player(ws=ws, name=player_name)
                await broadcast(room, "room_update", serialize_room(room))

            elif msg_type == "set_ready":
                if current_room is None:
                    await send(ws, "error", {"message": "未加入房间"})
                    continue
                player = current_room.players.get(player_id)
                if player is None:
                    await send(ws, "error", {"message": "玩家不存在"})
                    continue
                player.ready = bool(payload.get("ready"))
                await broadcast(current_room, "room_update", serialize_room(current_room))

                if len(current_room.players) == 2 and all(p.ready for p in current_room.players.values()):
                    colors = ["B", "W"]
                    for p, color in zip(current_room.players.values(), colors):
                        p.color = color
                    current_room.started = True
                    current_room.restart_votes = set()
                    current_room.last_move_pass = False
                    current_room.prev_board = None
                    for p in current_room.players.values():
                        await send(
                            p.ws,
                            "game_start",
                            {
                                "room": serialize_room(current_room),
                                "board": current_room.board,
                                "turn": current_room.turn,
                                "captures": current_room.captures,
                                "your_color": p.color,
                            },
                        )
                    for s in current_room.spectators.values():
                        await send(
                            s.ws,
                            "game_start",
                            {
                                "room": serialize_room(current_room),
                                "board": current_room.board,
                                "turn": current_room.turn,
                                "captures": current_room.captures,
                                "your_color": None,
                            },
                        )

            elif msg_type == "place":
                if current_room is None or not current_room.started:
                    await send(ws, "error", {"message": "对局未开始"})
                    continue
                player = current_room.players.get(player_id)
                if player is None or player.color is None:
                    await send(ws, "error", {"message": "玩家无效"})
                    continue
                if player.color != current_room.turn:
                    await send(ws, "error", {"message": "未轮到你"})
                    continue

                row = int(payload.get("row", -1))
                col = int(payload.get("col", -1))
                if not in_bounds(row, col):
                    await send(ws, "error", {"message": "落子位置无效"})
                    continue
                if current_room.board[row][col] != 0:
                    await send(ws, "error", {"message": "该位置已有棋子"})
                    continue

                board_before = copy_board(current_room.board)
                board_next = copy_board(current_room.board)
                color_val = 1 if player.color == "B" else 2
                opp_val = 2 if color_val == 1 else 1
                board_next[row][col] = color_val

                captured = 0
                for nr, nc in neighbors(row, col):
                    if board_next[nr][nc] == opp_val:
                        group, libs = group_and_liberties(board_next, nr, nc)
                        if len(libs) == 0:
                            for gr, gc in group:
                                board_next[gr][gc] = 0
                            captured += len(group)

                group, libs = group_and_liberties(board_next, row, col)
                if len(libs) == 0:
                    await send(ws, "error", {"message": "禁止自杀"})
                    continue

                if current_room.prev_board is not None and board_next == current_room.prev_board:
                    await send(ws, "error", {"message": "打劫禁止"})
                    continue

                current_room.board = board_next
                current_room.prev_board = board_before
                current_room.captures[player.color] += captured
                current_room.last_move_pass = False
                current_room.turn = "W" if current_room.turn == "B" else "B"

                await broadcast(
                    current_room,
                    "game_update",
                    {
                        "board": current_room.board,
                        "turn": current_room.turn,
                        "captures": current_room.captures,
                    },
                )

            elif msg_type == "pass":
                if current_room is None or not current_room.started:
                    await send(ws, "error", {"message": "对局未开始"})
                    continue
                player = current_room.players.get(player_id)
                if player is None or player.color is None:
                    await send(ws, "error", {"message": "玩家无效"})
                    continue
                if player.color != current_room.turn:
                    await send(ws, "error", {"message": "未轮到你"})
                    continue

                if current_room.last_move_pass:
                    territory = compute_territory(current_room.board)
                    score_b = territory["B"] + current_room.captures["B"]
                    score_w = territory["W"] + current_room.captures["W"]
                    await broadcast(
                        current_room,
                        "game_over",
                        {
                            "board": current_room.board,
                            "territory": territory,
                            "captures": current_room.captures,
                            "score": {"B": score_b, "W": score_w},
                            "reason": "双方停一手",
                        },
                    )
                    current_room.started = False
                    continue

                current_room.last_move_pass = True
                current_room.prev_board = copy_board(current_room.board)
                current_room.turn = "W" if current_room.turn == "B" else "B"
                await broadcast(
                    current_room,
                    "game_update",
                    {
                        "board": current_room.board,
                        "turn": current_room.turn,
                        "captures": current_room.captures,
                    },
                )

            elif msg_type == "resign":
                if current_room is None or not current_room.started:
                    await send(ws, "error", {"message": "对局未开始"})
                    continue
                player = current_room.players.get(player_id)
                if player is None or player.color is None:
                    await send(ws, "error", {"message": "玩家无效"})
                    continue
                winner = "W" if player.color == "B" else "B"
                await broadcast(
                    current_room,
                    "game_over",
                    {
                        "board": current_room.board,
                        "territory": compute_territory(current_room.board),
                        "captures": current_room.captures,
                        "score": {"B": current_room.captures["B"], "W": current_room.captures["W"]},
                        "reason": f"{player.color}认输，{winner}胜",
                    },
                )
                current_room.started = False

            elif msg_type == "request_restart":
                if current_room is None:
                    await send(ws, "error", {"message": "未加入房间"})
                    continue
                if player_id not in current_room.players:
                    await send(ws, "error", {"message": "只有玩家可重新开局"})
                    continue
                current_room.restart_votes.add(player_id)
                if len(current_room.restart_votes) == len(current_room.players) == 2:
                    current_room.board = [[0 for _ in range(19)] for _ in range(19)]
                    current_room.captures = {"B": 0, "W": 0}
                    current_room.turn = "B"
                    current_room.started = False
                    current_room.last_move_pass = False
                    current_room.prev_board = None
                    current_room.restart_votes = set()
                    for p in current_room.players.values():
                        p.ready = False
                        p.color = None
                    await broadcast(current_room, "room_update", serialize_room(current_room))
                else:
                    await send(ws, "info", {"message": "已请求重新开局，等待对方确认"})

            elif msg_type == "leave":
                break

            else:
                await send(ws, "error", {"message": "未知消息类型"})

    except WebSocketDisconnect:
        pass
    finally:
        if current_room:
            if player_id in current_room.players:
                del current_room.players[player_id]
            if player_id in current_room.spectators:
                del current_room.spectators[player_id]
            if len(current_room.players) == 0 and len(current_room.spectators) == 0:
                rooms.pop(current_room.room_id, None)
            else:
                await broadcast(current_room, "room_update", serialize_room(current_room))
