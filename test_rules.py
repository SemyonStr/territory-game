import unittest

from pathlib import Path
from tempfile import TemporaryDirectory

from game import Game, NO_MOVES, RuleError, opponent
from judge import check_boundary, edge_inside, face, polygon_mask, solve, territory
from server import Rooms


EXAMPLE = b"""4
.RRBR
RBBRR
RBBR.
RRRBB
.BBB.
3
4 1 1 2 1 2 2 1 2
3 3 3 3 4 4 3
3 3 1 3 2 4 1
9 1 0 2 0 3 1 4 1 3 2 2 3 1 3 0 2 0 1
"""


class BoundaryTest(unittest.TestCase):
    def test_official_example_captures_one_and_three(self):
        self.assertEqual(solve(EXAMPLE), "OK\n1 3\n")

    def test_valid_border_with_no_captures_prints_empty_second_line(self):
        self.assertEqual(solve(b"1\nBB\nB.\n0\n3 0 0 1 0 0 1\n"), "OK\n\n")

    def test_error_priority(self):
        self.assertEqual(check_boundary(4, {}, [], ((0, 0), (1, 0), (2, 0)))[0],
                         "Not neighbors")
        points = {(0, 0): "R", (1, 0): "B"}
        self.assertEqual(check_boundary(4, points, [], ((0, 0), (1, 0), (1, 1)))[0],
                         "No point")

    def test_distinct_vertices_can_self_intersect(self):
        vertices = ((0, 0), (1, 1), (0, 1), (1, 0))
        points = dict.fromkeys(vertices, "B")
        self.assertEqual(check_boundary(4, points, [], vertices)[0], "Self-intersection")
        points[(1, 0)] = "R"
        self.assertEqual(check_boundary(4, points, [], vertices)[0], "Different colors")

    def test_rotated_and_reversed_wall_is_duplicate(self):
        vertices = ((0, 0), (1, 0), (1, 1))
        old = territory(4, "B", vertices)
        self.assertEqual(check_boundary(4, dict.fromkeys(vertices, "B"), [old],
                                        ((1, 0), (0, 0), (1, 1)))[0], "Duplicate")

    def test_a_diagonal_can_enter_a_territory_between_grid_points(self):
        old = territory(4, "B", ((0, 0), (1, 0), (1, 1)))
        candidate = ((0, 1), (1, 0), (1, 1))
        self.assertEqual(check_boundary(4, dict.fromkeys(candidate, "B"), [old], candidate)[0], "Inside")


class GameTest(unittest.TestCase):
    def test_point_confirmation_and_cancellation(self):
        game = Game(4)
        game.click((0, 0))
        self.assertEqual(game.turn, "B")
        game.click((0, 0))
        game.click((1, 0))
        game.cancel_turn()
        game.cancel_turn()
        self.assertEqual(game.points, {(0, 0): "B"})
        self.assertEqual(game.turn, "R")
        game.click((1, 0))
        game.click((1, 0))
        self.assertEqual(game.points, {(0, 0): "B", (1, 0): "R"})
        self.assertEqual(game.turn, "B")

    def test_capture_supersedes_nested_walls_and_keeps_turn(self):
        game = Game(4, first="R")
        tokens = EXAMPLE.split()
        game.points = {(x, y): chr(value) for y, row in enumerate(tokens[1:6])
                       for x, value in enumerate(row) if value != ord(".")}
        game.territories = [
            territory(4, "B", ((1, 1), (2, 1), (2, 2), (1, 2))),
            territory(4, "B", ((3, 3), (3, 4), (4, 3))),
            territory(4, "R", ((3, 1), (3, 2), (4, 1))),
        ]
        boundary = ((1, 0), (2, 0), (3, 1), (4, 1), (3, 2), (2, 3), (1, 3), (0, 2), (0, 1))
        for point in (*boundary, boundary[0]):
            game.click(point)
        self.assertEqual([area.vertices for area in game.territories],
                         [((3, 3), (3, 4), (4, 3)), boundary])
        self.assertEqual(game.points[(1, 2)], "R")
        self.assertEqual(game.turn, "R")
        self.assertTrue(game.snapshot()["extra_turn"])
        self.assertEqual(game.snapshot()["scores"], {"B": 1, "R": 15})

    def test_capture_on_extra_turn_scores_and_passes_to_opponent(self):
        game = Game(4)
        first = ((0, 0), (1, 0), (0, 1))
        second = ((3, 3), (4, 3), (3, 4))
        game.points = dict.fromkeys(first + second, "B")
        for point in (*first, first[0]):
            game.action("B", "click", point)
        self.assertEqual(game.turn, "B")
        self.assertTrue(game.snapshot()["extra_turn"])

        for point in (*second, second[0]):
            game.action("B", "click", point)
        self.assertEqual(game.turn, "R")
        self.assertFalse(game.snapshot()["extra_turn"])
        self.assertEqual(game.snapshot()["scores"], {"B": 2, "R": 0})
        with self.assertRaisesRegex(RuleError, "Сейчас ход соперника"):
            game.action("B", "click", (2, 2))

    def test_cancel_preserves_extra_turn_and_confirming_point_uses_it(self):
        game = Game(4)
        wall = ((0, 0), (1, 0), (0, 1))
        game.points = dict.fromkeys(wall, "B")
        for point in (*wall, wall[0]):
            game.click(point)

        game.click((2, 2))
        game.cancel_turn()
        self.assertNotIn((2, 2), game.points)
        self.assertEqual(game.turn, "B")
        self.assertTrue(game.extra_turn)

        game.click((2, 2))
        game.click((2, 2))
        self.assertEqual(game.turn, "R")
        self.assertFalse(game.extra_turn)

    def test_adjacent_triangles_merge_without_granting_another_turn(self):
        game = Game(4, first="R", treasures=((0, 0),))
        game.points = {(x, y): "R" if x <= 1 and y <= 1 else "B"
                       for x in range(5) for y in range(5)}
        first = ((0, 0), (1, 0), (1, 1))
        second = ((0, 0), (1, 1), (0, 1))
        for point in (*first, first[0]):
            game.click(point)
        self.assertTrue(game.extra_turn)
        self.assertEqual(game.scores()["R"], 4)
        for point in (*second, second[0]):
            game.click(point)
        self.assertEqual(len(game.territories), 1)
        self.assertEqual(len(game.territories[0].wall), 4)
        self.assertEqual(game.scores()["R"], 10)
        self.assertFalse(game.extra_turn)
        self.assertEqual(game.turn, "B")
        self.assertFalse(game._has_wall("R"))
        self.assertTrue(edge_inside(4, (0, 0), (1, 1), game.territories))

    def test_single_capture_joins_both_neighbors_and_removes_their_seams(self):
        game = Game(4)
        game.points = {(x, y): "B" for x in range(4) for y in range(2)}
        for x in (0, 2, 1):
            game.turn = "B"
            for point in ((x, 0), (x + 1, 0), (x + 1, 1), (x, 1), (x, 0)):
                game.click(point)
        self.assertEqual(len(game.territories), 1)
        self.assertEqual(game.scores()["B"], 6)
        self.assertEqual(len(game.territories[0].wall), 8)
        self.assertTrue(edge_inside(4, (1, 0), (1, 1), game.territories))
        self.assertTrue(edge_inside(4, (2, 0), (2, 1), game.territories))

    def test_corner_contact_stays_separate_and_a_hole_stays_open(self):
        game = Game(4)
        game.points = {(x, y): "B" for x in range(4) for y in range(4)}
        for x, y in ((0, 0), (1, 1)):
            game.turn = "B"
            for point in ((x, y), (x + 1, y), (x + 1, y + 1), (x, y + 1), (x, y)):
                game.click(point)
        self.assertEqual(len(game.territories), 2)

        game = Game(4)
        game.points = {(x, y): "B" for x in range(4) for y in range(4)}
        ring = ((0, 0), (1, 0), (2, 0), (2, 1), (2, 2), (1, 2), (0, 2), (0, 1))
        for x, y in ring:
            game.turn = "B"
            for point in ((x, y), (x + 1, y), (x + 1, y + 1), (x, y + 1), (x, y)):
                game.click(point)
        self.assertEqual(len(game.territories), 1)
        self.assertEqual(game.scores()["B"], 16)
        area = game.territories[0]
        self.assertEqual(len(area.contours), 2)
        self.assertEqual(area.mask & face(4, 1, 1, 0), 0)
        drawn_mask = polygon_mask(4, area.contours[0]) ^ polygon_mask(4, area.contours[1])
        self.assertEqual(drawn_mask, area.mask)
        self.assertEqual(game.snapshot()["territories"][0]["contours"], area.contours)
        self.assertTrue(game._has_wall("B"))
        game.turn = "B"
        for point in ((1, 1), (2, 1), (2, 2), (1, 2), (1, 1)):
            game.click(point)
        self.assertEqual(game.scores()["B"], 18)
        self.assertFalse(game._has_wall("B"))

    def test_last_confirmed_point_ends_game_when_both_players_are_blocked(self):
        game = Game(4)
        game.points = {(x, y): "B" if x % 2 == 0 else "R"
                       for x in range(5) for y in range(5) if (x, y) != (4, 4)}
        game.click((4, 4))
        self.assertFalse(game.finished)
        game.click((4, 4))
        result = game.snapshot()
        self.assertTrue(result["finished"])
        self.assertEqual(result["winner"], "draw")
        self.assertEqual(result["message"], NO_MOVES)
        self.assertEqual(len(game.points), 25)
        with self.assertRaisesRegex(RuleError, "уже завершена"):
            game.action("R", "click", (0, 0))

    def test_full_board_skips_a_player_without_a_wall(self):
        game = Game(4)
        game.points = {(x, y): "B" if x == 0 else "R"
                       for x in range(5) for y in range(5) if (x, y) != (4, 4)}
        game.turn = "R"
        game.click((4, 4))
        game.click((4, 4))
        self.assertFalse(game.finished)
        self.assertEqual(game.turn, "R")
        self.assertIn("нет доступных стен", game.message)

    def test_full_board_can_still_allow_walls(self):
        game = Game(4)
        game.points = dict.fromkeys(((x, y) for y in range(5) for x in range(5)), "B")
        game._check_game_end()
        self.assertFalse(game.finished)
        wall = (tuple((x, 0) for x in range(5)) + tuple((4, y) for y in range(1, 5))
                + tuple((x, 4) for x in range(3, -1, -1)) + tuple((0, y) for y in range(3, 0, -1)))
        for point in (*wall, wall[0]):
            game.click(point)
        self.assertTrue(game.finished)
        self.assertEqual(game.snapshot()["winner"], "B")
        self.assertEqual(game.message, NO_MOVES)


class RoomTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.rooms = Rooms(Path(folder.name) / "history.sqlite3")

    def test_network_requires_distinct_nonempty_player_names(self):
        with self.assertRaisesRegex(RuleError, "Введи имя"):
            self.rooms.create({"size": 4, "mode": "network", "player_name": "  "})
        first = self.rooms.create({"size": 4, "mode": "network", "player_name": "  Анна   Иванова  "})
        room = self.rooms.access(first["id"])
        with self.assertRaisesRegex(RuleError, "Введи имя"):
            self.rooms.join(room, {})
        with self.assertRaisesRegex(RuleError, "имя уже используется"):
            self.rooms.join(room, {"player_name": "анна иванова"})
        self.assertTrue(room.waiting)
        self.assertEqual(room.names[first["seat"]], "Анна Иванова")
        with self.assertRaisesRegex(RuleError, "до 24 символов"):
            self.rooms.join(room, {"player_name": "А" * 25})
        second = self.rooms.join(room, {"player_name": "  Борис "})
        self.assertEqual(second["names"][second["seat"]], "Борис")

    def test_second_player_joins_and_only_opponent_can_accept(self):
        rooms = self.rooms
        first = rooms.create({"size": 4, "mode": "network", "player_name": "Анна"})
        self.assertEqual(rooms.available()["rooms"][0]["id"], first["id"])
        room = rooms.access(first["id"])
        second = rooms.join(room, {"player_name": "Борис"})
        self.assertEqual(rooms.available()["rooms"], [])
        self.assertEqual(second["seat"], opponent(first["seat"]))
        rooms.action(room, first["seat"], {"action": "offer"})
        with self.assertRaises(RuleError):
            rooms.action(room, first["seat"], {"action": "accept"})
        result = rooms.action(room, second["seat"], {"action": "accept"})
        self.assertTrue(result["game"]["finished"])
        self.assertEqual(result["game"]["winner"], "draw")
