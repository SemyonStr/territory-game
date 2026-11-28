"""Один процесс обслуживает интерфейс, партии и комнаты."""

import argparse
import json
import re
import secrets
from dataclasses import dataclass
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from threading import Lock
from urllib.parse import parse_qs, urlencode, urlsplit

from game import Game, RuleError, opponent


STATIC_DIRECTORY = Path(__file__).resolve().parent / "web"
STATIC_FILES = {
    "/": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
}
ROOM_ID = re.compile(r"[0-9A-F]{6}")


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
    def __init__(self, address: tuple[str, int], access_key: str | None = None) -> None:
        self.rooms = Rooms()
        self.access_key = access_key
        super().__init__(address, Handler)

    def server_bind(self) -> None:
        # Reverse DNS в HTTPServer может задержать запуск. Для игры достаточно IPv4-адреса.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class Handler(BaseHTTPRequestHandler):
    server: GameServer

    def reply(self, status: int, data: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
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
        location = urlsplit(self.path)
        path = location.path
        if self.server.access_key is not None and not self.allow_invite(method, path, location.query):
            return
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
        if data.get("waiting"):
            invite = {"room": data["id"]}
            if self.server.access_key:
                invite["key"] = self.server.access_key
            data["invite"] = "/?" + urlencode(invite)
        self.json_reply(status, data)

    def allow_invite(self, method: str, path: str, query: str) -> bool:
        key = self.server.access_key
        if key is None:
            return True
        params = parse_qs(query)
        provided = params.get("key", [""])[0]
        if method == "GET" and path == "/" and secrets.compare_digest(provided.encode(), key.encode()):
            cookie = SimpleCookie()
            cookie["game_invite"] = key
            cookie["game_invite"]["path"] = "/"
            cookie["game_invite"]["httponly"] = True
            cookie["game_invite"]["secure"] = True
            cookie["game_invite"]["samesite"] = "Lax"
            room = params.get("room", [""])[0]
            destination = "/?" + urlencode({"room": room}) if ROOM_ID.fullmatch(room) else "/"
            self.send_response(HTTPStatus.SEE_OTHER)
            self.send_header("Location", destination)
            self.send_header("Set-Cookie", cookie["game_invite"].OutputString())
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return False

        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except CookieError:
            pass
        invitation = cookie.get("game_invite")
        if invitation and secrets.compare_digest(invitation.value.encode(), key.encode()):
            return True
        self.json_reply(HTTPStatus.FORBIDDEN, {"error": "Открой игру по ссылке-приглашению."})
        return False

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
