"""Один процесс обслуживает интерфейс, партии и комнаты."""

import argparse
import json
import secrets
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit

from game import Game, RuleError, opponent


STATIC_DIRECTORY = Path(__file__).resolve().parent / "web"
STATIC_FILES = {
    "/": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
}


class RequestError(ValueError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class Room:
    id: str
    mode: str
    game: Game
    seats: dict[str, str]
    version: int = 0

    @property
    def waiting(self) -> bool:
        return self.mode == "network" and len(self.seats) == 1

    def response(self, seat: str) -> dict:
        return {"id": self.id, "mode": self.mode, "seat": seat,
                "waiting": self.waiting, "version": self.version, "game": self.game.snapshot()}


class Rooms:
    def __init__(self) -> None:
        self.rooms: dict[str, Room] = {}
        self.lock = Lock()

    def available(self) -> dict:
        return {"rooms": [{"id": room.id, "size": room.game.size}
                          for room in self.rooms.values() if room.waiting]}

    def create(self, body: dict) -> dict:
        mode = body.get("mode")
        if mode not in ("local", "network"):
            raise RuleError("Укажи режим игры.")
        game = Game(body.get("size"))
        room_id = secrets.token_hex(3).upper()
        while room_id in self.rooms:
            room_id = secrets.token_hex(3).upper()
        token = secrets.token_urlsafe(24)
        seat = "local" if mode == "local" else secrets.choice(("B", "R"))
        room = Room(room_id, mode, game, {token: seat})
        self.rooms[room_id] = room
        return {**room.response(seat), "token": token}

    def access(self, room_id: str) -> Room:
        room = self.rooms.get(room_id)
        if room is None:
            raise RequestError(HTTPStatus.NOT_FOUND, "Комната не найдена.")
        return room

    def join(self, room: Room) -> dict:
        if not room.waiting:
            raise RequestError(HTTPStatus.CONFLICT, "В этой комнате уже два игрока.")
        token = secrets.token_urlsafe(24)
        seat = opponent(next(iter(room.seats.values())))
        room.seats[token] = seat
        room.version += 1
        return {**room.response(seat), "token": token}

    def action(self, room: Room, seat: str, body: dict) -> dict:
        if room.waiting:
            raise RequestError(HTTPStatus.CONFLICT, "Подожди второго игрока.")
        name = body.get("action")
        actor = seat
        if seat == "local":
            actor = room.game.turn
            if name in ("accept", "decline") and room.game.finish_offer is not None:
                actor = opponent(room.game.finish_offer)

        point = (body.get("x"), body.get("y")) if name == "click" else None
        room.game.action(actor, name, point)
        room.version += 1
        return room.response(seat)


class GameServer(ThreadingHTTPServer):
    def __init__(self, address: tuple[str, int]) -> None:
        self.rooms = Rooms()
        super().__init__(address, Handler)


class Handler(BaseHTTPRequestHandler):
    server: GameServer

    def reply(self, status: int, data: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def json_reply(self, status: int, data: dict) -> None:
        self.reply(status, json.dumps(data, ensure_ascii=False).encode(), "application/json")

    def token(self) -> str:
        scheme, _, token = self.headers.get("Authorization", "").partition(" ")
        return token if scheme.lower() == "bearer" else ""

    def read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 <= length <= 4096:
                raise RequestError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Запрос слишком большой.")
            body = json.loads(self.rfile.read(length)) if length else {}
            if not isinstance(body, dict):
                raise RuleError("Тело запроса должно быть объектом JSON.")
            return body
        except RequestError:
            raise
        except (ValueError, UnicodeError) as error:
            raise RuleError("Некорректные данные запроса.") from error

    def route(self, method: str, path: str, body: dict) -> tuple[int, dict]:
        rooms = self.server.rooms
        parts = path.strip("/").split("/")
        with rooms.lock:
            if parts == ["api", "rooms"]:
                if method == "GET":
                    return HTTPStatus.OK, rooms.available()
                return HTTPStatus.CREATED, rooms.create(body)
            if len(parts) not in (3, 4) or parts[:2] != ["api", "rooms"]:
                raise RequestError(HTTPStatus.NOT_FOUND, "Страница не найдена.")

            room = rooms.access(parts[2])
            endpoint = parts[3] if len(parts) == 4 else ""
            if method == "POST" and endpoint == "join":
                return HTTPStatus.OK, rooms.join(room)
            seat = room.seats.get(self.token())
            if seat is None:
                raise RequestError(HTTPStatus.FORBIDDEN, "Подключись к комнате, чтобы играть.")
            if method == "GET" and not endpoint:
                return HTTPStatus.OK, room.response(seat)
            if method == "POST" and endpoint == "action":
                return HTTPStatus.OK, rooms.action(room, seat, body)
            if method == "POST" and endpoint == "leave":
                if room.waiting or room.mode == "local":
                    del rooms.rooms[room.id]
                return HTTPStatus.OK, {"left": True}
            raise RequestError(HTTPStatus.NOT_FOUND, "Действие не найдено.")

    def handle_request(self, method: str) -> None:
        path = urlsplit(self.path).path
        if method == "GET" and path in STATIC_FILES:
            filename, content_type = STATIC_FILES[path]
            self.reply(HTTPStatus.OK, (STATIC_DIRECTORY / filename).read_bytes(), content_type)
            return

        try:
            body = self.read_json() if method == "POST" else {}
            status, data = self.route(method, path, body)
        except RequestError as error:
            status, data = error.status, {"error": str(error)}
        except RuleError as error:
            status, data = HTTPStatus.BAD_REQUEST, {"error": str(error)}
        self.json_reply(status, data)

    def do_GET(self) -> None:
        self.handle_request("GET")

    def do_POST(self) -> None:
        self.handle_request("POST")

    def log_message(self, format: str, *args: object) -> None:
        pass  # Опрос состояния не засоряет вывод при демонстрации.


def main() -> None:
    parser = argparse.ArgumentParser(description="Запустить игру «Точка захвата»")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    with GameServer((args.host, args.port)) as server:
        print(f"Игра запущена: http://{args.host}:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
