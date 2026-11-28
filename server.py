"""Один процесс обслуживает интерфейс, партии и комнаты."""

import argparse
import json
import os
import re
import secrets
import sqlite3
from dataclasses import dataclass, field
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from threading import Lock
from time import monotonic
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

from bot import LEVELS, choose_move, play_move
from game import Game, RuleError, opponent
from match_history import MatchHistory


STATIC_DIRECTORY = Path(__file__).resolve().parent / "web"
STATIC_FILES = {
    "/": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
    "/typography.css": ("typography.css", "text/css"),
}
MUSIC_FILE = "BandLabSong.mp3"
ROOM_ID = re.compile(r"[0-9A-F]{6}")


class RequestError(ValueError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


DEMO_SPEEDS = (250, 600, 1200, 2400)
HISTORY_MODES = ("local", "network")


def player_name(body: dict) -> str:
    name = body.get("player_name")
    if not isinstance(name, str):
        raise RuleError("Введи имя игрока.")
    name = " ".join(name.split())
    if not name:
        raise RuleError("Введи имя игрока.")
    if len(name) > 24:
        raise RuleError("Имя игрока должно содержать до 24 символов.")
    return name


def difficulty(value: str) -> str:
    if value not in LEVELS:
        raise RuleError("Выбери один из трёх уровней компьютера.")
    return value


@dataclass
class Room:
    id: str
    mode: str
    game: Game
    seats: dict[str, str]
    seconds: int = 0
    version: int = 0
    deadline: float | None = None
    bot_due: float = 0
    bots: dict[str, str] = field(default_factory=dict)
    speed: int = 600
    names: dict[str, str] = field(default_factory=dict)
    frames: list[dict] = field(default_factory=list)
    match_id: str = field(default_factory=lambda: uuid4().hex)
    saved: bool = False

    @property
    def waiting(self) -> bool:
        return self.mode == "network" and len(self.seats) == 1

    def schedule_turn(self) -> None:
        now = monotonic()
        self.deadline = now + self.seconds if self.seconds and not self.game.finished else None
        self.bot_due = now + self.speed / 1000

    def response(self, seat: str) -> dict:
        remaining = (max(0, round((self.deadline - monotonic()) * 1000))
                     if self.deadline is not None else None)
        return {"id": self.id, "mode": self.mode, "seat": seat,
                "waiting": self.waiting, "version": self.version, "game": self.game.snapshot(),
                "remaining_ms": remaining, "bots": self.bots.copy(), "speed": self.speed,
                "names": self.names.copy()}


class Rooms:
    def __init__(self, history_path: Path | None = None) -> None:
        self.rooms: dict[str, Room] = {}
        self.lock = Lock()
        path = history_path if history_path is not None else Path(os.getenv(
            "TERRITORY_HISTORY_PATH",
            str(STATIC_DIRECTORY.parent / "match-history.sqlite3"),
        ))
        self.history = MatchHistory(path)

    def available(self) -> dict:
        return {"rooms": [{"id": room.id, "size": room.game.size}
                          for room in self.rooms.values() if room.waiting]}

    def create(self, body: dict) -> dict:
        mode = body.get("mode")
        if mode not in ("local", "network", "bot", "demo"):
            raise RuleError("Укажи режим игры.")
        seconds = body.get("seconds", 0)
        if type(seconds) is not int or not 0 <= seconds <= 300:
            raise RuleError("Выбери время на ход от 1 до 300 секунд или отключи таймер.")
        with_treasures = body.get("treasures", False)
        if type(with_treasures) is not bool:
            raise RuleError("Укажи, включены ли клады.")
        game = Game(body.get("size"))
        if with_treasures:
            cells = [(x, y) for y in range(game.size) for x in range(game.size)]
            game.treasures = frozenset(secrets.SystemRandom().sample(cells, max(1, len(cells) // 10)))

        room_id = secrets.token_hex(3).upper()
        while room_id in self.rooms:
            room_id = secrets.token_hex(3).upper()
        token = secrets.token_urlsafe(24)
        seat = {"local": "local", "demo": "spectator", "bot": "B"}.get(mode)
        if mode == "network":
            seat = secrets.choice(("B", "R"))
        room = Room(room_id, mode, game, {token: seat}, seconds=seconds)
        if mode == "network":
            room.names[seat] = player_name(body)
        if mode == "local":
            room.names = {"B": "Чёрные", "R": "Красные"}
            room.frames.append(game.snapshot())
        if mode in ("bot", "demo"):
            room.bots["R"] = difficulty(body.get("red_level", "medium"))
        if mode == "demo":
            room.bots["B"] = difficulty(body.get("black_level", "hard"))
            room.speed = self.demo_speed(body)
        if not room.waiting:
            room.schedule_turn()
        self.rooms[room_id] = room
        return {**room.response(seat), "token": token}

    def access(self, room_id: str) -> Room:
        room = self.rooms.get(room_id)
        if room is None:
            raise RequestError(HTTPStatus.NOT_FOUND, "Комната не найдена.")
        return room

    def join(self, room: Room, body: dict) -> dict:
        if not room.waiting:
            raise RequestError(HTTPStatus.CONFLICT, "В этой комнате уже два игрока.")
        token = secrets.token_urlsafe(24)
        seat = opponent(next(iter(room.seats.values())))
        name = player_name(body)
        if name.casefold() == next(iter(room.names.values())).casefold():
            raise RuleError("Это имя уже используется в комнате. Выбери другое.")
        room.names[seat] = name
        room.seats[token] = seat
        room.frames.append(room.game.snapshot())
        room.schedule_turn()
        room.version += 1
        return {**room.response(seat), "token": token}

    def save_finished(self, room: Room) -> None:
        if room.mode in HISTORY_MODES and room.game.finished and not room.saved:
            try:
                self.history.save(room.match_id, room.mode, room.names, room.frames)
            except sqlite3.Error as error:
                raise RequestError(HTTPStatus.SERVICE_UNAVAILABLE,
                                   "История временно недоступна. Попробуй ещё раз.") from error
            room.saved = True

    def record_turn(self, room: Room) -> None:
        if room.mode in HISTORY_MODES:
            room.frames.append(room.game.snapshot())
        room.schedule_turn()
        self.save_finished(room)

    def expire(self, room: Room) -> None:
        if room.deadline is not None and monotonic() >= room.deadline:
            room.game.skip_turn("Время истекло. Ход передан сопернику.")
            room.version += 1
            self.record_turn(room)

    def progress(self, room: Room) -> None:
        self.expire(room)
        self.save_finished(room)
        game = room.game
        if game.finished or game.turn not in room.bots or monotonic() < room.bot_due:
            return
        move = choose_move(game, room.bots[game.turn])
        if move is not None:
            play_move(game, move)
        else:
            game.skip_turn("У компьютера нет доступного хода.")
        room.version += 1
        self.record_turn(room)

    @staticmethod
    def demo_speed(body: dict) -> int:
        speed = body.get("speed", 600)
        if type(speed) is not int or speed not in DEMO_SPEEDS:
            raise RuleError("Выбери скорость демонстрации.")
        return speed

    def action(self, room: Room, seat: str, body: dict) -> dict:
        if room.waiting:
            raise RequestError(HTTPStatus.CONFLICT, "Подожди второго игрока.")
        self.expire(room)
        self.save_finished(room)
        game = room.game
        name = body.get("action")
        if name == "difficulty" and room.mode in ("bot", "demo"):
            color = body.get("color", "R")
            if color not in tuple(room.bots):
                raise RuleError("Выбери цвет компьютера.")
            room.bots[color] = difficulty(body.get("level"))
        elif name == "speed" and room.mode == "demo":
            room.speed = self.demo_speed(body)
            room.bot_due = monotonic() + room.speed / 1000
        else:
            if seat == "spectator":
                raise RuleError("В этом режиме ходят компьютеры.")
            actor = seat if seat != "local" else game.turn
            if seat == "local" and name in ("accept", "decline") and game.finish_offer is not None:
                actor = opponent(game.finish_offer)
            if name in ("click", "cancel") and body.get("turn", game.turn_number) != game.turn_number:
                raise RequestError(HTTPStatus.CONFLICT, "Этот ход уже завершён.")
            point = (body.get("x"), body.get("y")) if name == "click" else None
            before = game.turn_number
            game.action(actor, name, point)
            if name == "offer" and room.mode == "bot":
                game.action(opponent(actor), "accept")
            room.version += 1
            if game.turn_number != before or game.finished:
                self.record_turn(room)
            return room.response(seat)
        room.version += 1
        return room.response(seat)


class GameServer(ThreadingHTTPServer):
    def __init__(self, address: tuple[str, int], access_key: str | None = None,
                 history_path: Path | None = None) -> None:
        self.rooms = Rooms(history_path)
        self.access_key = access_key
        super().__init__(address, Handler)

    def service_actions(self) -> None:
        with self.rooms.lock:
            for room in self.rooms.rooms.values():
                try:
                    self.rooms.expire(room)
                except RequestError:
                    # При следующем запросе комнаты сервер повторит запись партии.
                    pass

    def server_bind(self) -> None:
        # Reverse DNS в HTTPServer может задержать запуск. Для игры достаточно IPv4-адреса.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class Handler(BaseHTTPRequestHandler):
    server: GameServer

    def reply(self, status: int, data: bytes, content_type: str,
              headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        if content_type.startswith("text/") or content_type == "application/json":
            content_type += "; charset=utf-8"
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def music_reply(self) -> None:
        path = STATIC_DIRECTORY / MUSIC_FILE
        size = path.stat().st_size
        request_range = self.headers.get("Range")
        headers = {"Accept-Ranges": "bytes"}
        if request_range is None:
            self.reply(HTTPStatus.OK, path.read_bytes(), "audio/mpeg", headers)
            return

        match = re.fullmatch(r"bytes=(\d{0,20})-(\d{0,20})", request_range)
        start, end = size, size - 1
        if match:
            first, last = match.groups()
            if first:
                start = int(first)
                if last:
                    end = min(end, int(last))
            elif last:
                start = max(0, size - int(last))
        if start > end:
            headers["Content-Range"] = f"bytes */{size}"
            self.reply(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE, b"", "audio/mpeg", headers)
            return

        with path.open("rb") as stream:
            stream.seek(start)
            chunk = stream.read(end - start + 1)
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        self.reply(HTTPStatus.PARTIAL_CONTENT, chunk, "audio/mpeg", headers)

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
        if method == "GET" and parts[:2] == ["api", "history"]:
            try:
                if len(parts) == 2:
                    return HTTPStatus.OK, rooms.history.listing()
                if len(parts) == 3 and re.fullmatch(r"[a-f0-9]{32}", parts[2]):
                    match = rooms.history.replay(parts[2])
                    if match is not None:
                        return HTTPStatus.OK, match
            except sqlite3.Error as error:
                raise RequestError(HTTPStatus.SERVICE_UNAVAILABLE,
                                   "История временно недоступна.") from error
            raise RequestError(HTTPStatus.NOT_FOUND, "Эта партия не найдена.")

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
                return HTTPStatus.OK, rooms.join(room, body)
            seat = room.seats.get(self.token())
            if seat is None:
                raise RequestError(HTTPStatus.FORBIDDEN, "Подключись к комнате, чтобы играть.")
            if method == "GET" and not endpoint:
                rooms.progress(room)
                return HTTPStatus.OK, room.response(seat)
            if method == "POST" and endpoint == "action":
                return HTTPStatus.OK, rooms.action(room, seat, body)
            if method == "POST" and endpoint == "leave":
                if room.waiting or room.mode != "network":
                    rooms.save_finished(room)
                    del rooms.rooms[room.id]
                return HTTPStatus.OK, {"left": True}
            raise RequestError(HTTPStatus.NOT_FOUND, "Действие не найдено.")

    def handle_request(self, method: str) -> None:
        location = urlsplit(self.path)
        path = location.path
        if self.server.access_key is not None and not self.allow_invite(method, path, location.query):
            return
        if method == "GET" and path == "/" + MUSIC_FILE:
            self.music_reply()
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
