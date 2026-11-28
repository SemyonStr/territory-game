import sqlite3
import unittest
from contextlib import closing

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from bot import choose_move, play_move
from game import Game, NO_MOVES
from judge import territory
from server import RequestError, Rooms


class BotTest(unittest.TestCase):
    def test_all_levels_play_and_finish_a_game(self):
        for first, second in (("easy", "medium"), ("hard", "hard")):
            with self.subTest(first=first, second=second):
                game = Game(4, treasures=((1, 1),))
                levels = {"B": first, "R": second}
                for _ in range(75):
                    if game.finished:
                        break
                    before = game.turn_number
                    move = choose_move(game, levels[game.turn])
                    self.assertIsNotNone(move)
                    self.assertEqual(game.turn_number, before)
                    play_move(game, move)
                    self.assertEqual(game.turn_number, before + 1)
                    self.assertFalse(game.path)
                self.assertTrue(game.finished)

    def test_strong_bot_spends_only_one_bonus_move(self):
        game = Game(4)
        first = ((0, 0), (1, 0), (0, 1))
        second = ((3, 3), (4, 3), (3, 4))
        game.points = dict.fromkeys(first + second, "B")
        play_move(game, first)
        move = choose_move(game, "hard")
        self.assertGreaterEqual(len(move), 3)
        play_move(game, move)
        self.assertEqual(game.turn, "R")
        self.assertGreaterEqual(game.scores()["B"], 2)


class ExtensionTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "history.sqlite3"
        self.rooms = Rooms(self.path)

    def test_treasure_value_for_both_halves_and_new_owner(self):
        game = Game(4, treasures=((0, 0),))
        top = ((0, 0), (1, 0), (1, 1))
        bottom = ((0, 0), (1, 1), (0, 1))
        game.territories = [territory(4, "B", top), territory(4, "R", bottom)]
        self.assertEqual(game.scores(), {"B": 4, "R": 4})
        game.territories[1] = territory(4, "B", bottom)
        self.assertEqual(game.scores(), {"B": 10, "R": 0})
        game.territories = [territory(4, "R", ((0, 0), (1, 0), (1, 1), (0, 1)))]
        self.assertEqual(game.scores(), {"B": 0, "R": 10})

    def test_expiration_removes_draft_and_rejects_stale_click(self):
        with patch("server.monotonic", return_value=10):
            first = self.rooms.create({"size": 4, "mode": "network", "seconds": 15, "player_name": "Маша"})
            room = self.rooms.access(first["id"])
            self.assertIsNone(room.deadline)
            self.rooms.join(room, {"player_name": "Петя"})
            self.assertEqual(room.deadline, 25)
            self.rooms.action(room, "B", {"action": "click", "x": 1, "y": 2, "turn": 1})
        with patch("server.monotonic", return_value=25):
            with self.assertRaisesRegex(RequestError, "ход уже завершён"):
                self.rooms.action(room, "B", {"action": "click", "x": 1, "y": 2, "turn": 1})
            self.assertEqual(room.game.points, {})
            self.assertEqual(room.game.turn, "R")
            self.assertEqual(room.deadline, 40)
            self.assertEqual(len(room.frames), 2)

    def test_network_history_survives_restart_and_replays_confirmed_moves(self):
        with patch("server.secrets.choice", return_value="B"):
            first = self.rooms.create({"size": 4, "mode": "network",
                                       "player_name": "Саша", "treasures": True})
        room = self.rooms.access(first["id"])
        self.rooms.join(room, {"player_name": "Лена"})
        self.rooms.action(room, "B", {"action": "click", "x": 0, "y": 0})
        self.rooms.action(room, "B", {"action": "cancel"})
        for color, point in (("B", (0, 0)), ("R", (4, 4)), ("B", (1, 0)),
                             ("R", (4, 3))):
            self.rooms.action(room, color, {"action": "click", "x": point[0], "y": point[1]})
            self.rooms.action(room, color, {"action": "click", "x": point[0], "y": point[1]})
        for x, y in ((0, 1), (0, 0), (1, 0), (0, 1)):
            self.rooms.action(room, "B", {"action": "click", "x": x, "y": y})
        self.rooms.action(room, "B", {"action": "offer"})
        self.rooms.action(room, "R", {"action": "accept"})
        self.rooms.progress(room)  # Не записывает результат второй раз.
        history = Rooms(self.path).history
        listing = history.listing()
        self.assertEqual(len(listing["matches"]), 1)
        self.assertEqual(listing["ranking"][0]["name"], "Саша")
        self.assertEqual(listing["ranking"][0]["points"], 3)
        frames = history.replay(listing["matches"][0]["id"])["frames"]
        self.assertEqual(len(frames), 7)
        self.assertEqual(len(frames[0]["treasures"]), 1)
        self.assertEqual(frames[0]["treasures"], frames[-1]["treasures"])
        self.assertEqual(frames[1]["points"], [[0, 0, "B"]])
        self.assertTrue(frames[-2]["extra_turn"])
        self.assertEqual(frames[-1]["winner"], "B")

    def test_local_auto_finish_is_saved_once_and_replay_includes_the_final_point(self):
        first = self.rooms.create({"size": 4, "mode": "local"})
        room = self.rooms.access(first["id"])
        self.assertEqual(room.frames[0]["points"], [])
        room.game.points = {(x, y): "B" if x % 2 == 0 else "R"
                            for x in range(5) for y in range(5) if (x, y) != (4, 4)}
        for _ in range(2):
            result = self.rooms.action(room, "local", {"action": "click", "x": 4, "y": 4})
        self.assertEqual(result["game"]["message"], NO_MOVES)
        self.rooms.progress(room)
        history = Rooms(self.path).history
        saved = history.listing()
        self.assertEqual(saved["ranking"], [])
        self.assertEqual(len(saved["matches"]), 1)
        self.assertEqual(saved["matches"][0]["mode"], "local")
        replay = history.replay(saved["matches"][0]["id"])
        self.assertEqual(replay["black"], "Чёрные")
        self.assertEqual(replay["frames"][-1]["points"][-1], [4, 4, "B"])
        self.assertEqual(replay["frames"][-1]["message"], NO_MOVES)

    def test_old_matches_remain_network_matches_after_schema_upgrade(self):
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute("""
                CREATE TABLE matches (
                    id TEXT PRIMARY KEY, ended_at TEXT NOT NULL,
                    black TEXT NOT NULL, red TEXT NOT NULL, winner TEXT NOT NULL,
                    score_black INTEGER NOT NULL, score_red INTEGER NOT NULL, frames TEXT NOT NULL
                )
            """)
            connection.execute("INSERT INTO matches VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                               ("old", "2026-11-28", "Саша", "Лена", "B", 2, 0, "[]"))
        history = self.rooms.history.listing()
        self.assertEqual(history["matches"][0]["mode"], "network")
        self.assertEqual(history["ranking"][0]["name"], "Саша")
        self.assertEqual(history["ranking"][0]["points"], 3)
        self.assertEqual(self.rooms.history.replay("old")["frames"], [])

    def test_change_difficulty_and_demo_speed(self):
        first = self.rooms.create({"size": 4, "mode": "bot", "red_level": "easy"})
        room = self.rooms.access(first["id"])
        state = self.rooms.action(room, "B", {"action": "difficulty", "level": "hard"})
        self.assertEqual(state["bots"], {"R": "hard"})
        for _ in range(2):
            self.rooms.action(room, "B", {"action": "click", "x": 0, "y": 0})
        room.bot_due = 0
        self.rooms.progress(room)
        self.assertEqual(room.game.turn, "B")
        self.assertEqual(len(room.game.points), 2)

        demo = self.rooms.create({"size": 4, "mode": "demo",
                                  "black_level": "hard", "red_level": "medium"})
        room = self.rooms.access(demo["id"])
        with patch("server.monotonic", return_value=10):
            state = self.rooms.action(room, "spectator", {"action": "speed", "speed": 250})
        self.assertEqual(state["speed"], 250)
        self.assertEqual(room.bot_due, 10.25)
        with self.assertRaisesRegex(ValueError, "ходят компьютеры"):
            self.rooms.action(room, "spectator", {"action": "click", "x": 0, "y": 0})
        with patch("server.monotonic", return_value=11):
            self.rooms.progress(room)
        self.assertEqual(len(room.game.points), 1)
