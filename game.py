"""Правила партии для игроков и компьютерных стратегий."""

from collections.abc import Iterable

from judge import (Edge, Point, Polygon, Territory, check_boundary, contains_point, diagonal,
                   edge_inside, neighbors, territory)


NO_MOVES = "Партия завершена автоматически. Доступных ходов больше нет."


class RuleError(ValueError):
    pass


def opponent(color: str) -> str:
    return "R" if color == "B" else "B"


ERROR_MESSAGES = {
    "Not neighbors": "Выбери соседнюю точку по стороне или диагонали.",
    "No point": "Стена проходит через поставленные точки.",
    "Different colors": "Стена строится только через точки твоего цвета.",
    "Self-intersection": "Стена не должна пересекать саму себя.",
    "Duplicate": "Такая стена уже построена.",
    "Inside": "Стена не может проходить внутри захваченной территории.",
}


class Game:
    def __init__(self, size: int, first: str = "B", treasures: Iterable[Point] = ()) -> None:
        if type(size) is not int or not 4 <= size <= 20:
            raise RuleError("Размер поля должен быть от 4 до 20.")
        self.size = size
        self.turn = first
        self.turn_number = 1
        self.treasures = frozenset(treasures)
        self.extra_turn = False
        self.points: dict[Point, str] = {}
        self.territories: list[Territory] = []
        self.path: list[Point] = []
        self.pending_point: Point | None = None
        self.finish_offer: str | None = None
        self.finished = False
        self.message = ""

    def click(self, point: Point) -> None:
        if not all(type(value) is int and 0 <= value <= self.size for value in point):
            raise RuleError("Эта точка находится за пределами поля.")
        if not self.path:
            if point not in self.points:
                self.points[point] = self.turn
                self.pending_point = point
            elif self.points[point] != self.turn:
                raise RuleError("Эта точка принадлежит сопернику.")
            self.path.append(point)
            self.message = ""
            return

        if point == self.path[0]:
            if len(self.path) == 1 and self.pending_point == point:
                self._clear_draft()
                self._complete_turn()
                return
            if len(self.path) < 3:
                raise RuleError("Замкни стену через три или больше точек.")
            self._capture()
            return

        if self.points.get(point) != self.turn:
            raise RuleError("Выбери соседнюю точку своего цвета.")
        last = self.path[-1]
        if not neighbors(last, point):
            raise RuleError(ERROR_MESSAGES["Not neighbors"])
        if point in self.path:
            raise RuleError("Одна точка может входить в стену только один раз.")
        step = diagonal(last, point)
        if step is not None:
            cell, direction = step
            if any(diagonal(a, b) == (cell, -direction)
                   for a, b in zip(self.path, self.path[1:])):
                raise RuleError(ERROR_MESSAGES["Self-intersection"])
        if edge_inside(self.size, last, point, self.territories):
            raise RuleError(ERROR_MESSAGES["Inside"])
        self.path.append(point)

    def _clear_draft(self) -> None:
        self.pending_point = None
        self.path.clear()

    def _pass_turn(self) -> None:
        self.turn = opponent(self.turn)
        self.extra_turn = False

    def cancel_turn(self) -> None:
        if self.pending_point is not None:
            del self.points[self.pending_point]
        self._clear_draft()
        self.message = ""

    @staticmethod
    def _contours(wall: frozenset[Edge]) -> tuple[Polygon, ...]:
        # Каждая вершина остаточной границы имеет чётное число рёбер.
        # Замкнутые обходы описывают и внешний контур, и границы отверстий.
        graph: dict[Point, set[Point]] = {}
        for first, second in sorted(wall):
            graph.setdefault(first, set()).add(second)
            graph.setdefault(second, set()).add(first)
        contours = []
        while graph:
            start = next(iter(graph))
            point = start
            contour = []
            while True:
                contour.append(point)
                following = min(graph[point])
                graph[point].remove(following)
                graph[following].remove(point)
                if not graph[point]:
                    del graph[point]
                if not graph[following]:
                    del graph[following]
                point = following
                if point == start:
                    break
            contours.append(tuple(contour))
        return tuple(contours)

    def _keep_capture(self, new: Territory, captured: list[int]) -> None:
        captured_set = set(captured)
        remaining = []
        mask = new.mask
        wall = set(new.wall)
        for index, old in enumerate(self.territories):
            if index in captured_set:
                continue
            if old.color == new.color and not new.wall.isdisjoint(old.wall):
                mask |= old.mask
                wall.symmetric_difference_update(old.wall)
            else:
                remaining.append(old)
        if mask != new.mask:
            perimeter = frozenset(wall)
            contours = self._contours(perimeter)
            new = Territory(new.color, contours[0], mask, perimeter, contours)
        self.territories = [*remaining, new]

    def _capture(self) -> None:
        vertices = tuple(self.path)
        status, captured = check_boundary(self.size, self.points, self.territories, vertices)
        if status != "OK":
            raise RuleError(ERROR_MESSAGES[status])

        new = territory(self.size, self.turn, vertices)
        self._keep_capture(new, captured)
        for point, color in self.points.items():
            if color != self.turn and contains_point(self.size, new.mask, point):
                self.points[point] = self.turn

        self._clear_draft()
        if self.extra_turn:
            self._complete_turn("Территория захвачена. Ход передан сопернику.")
        else:
            self._complete_turn("Территория захвачена. Один дополнительный ход.", bonus=True)

    def _has_wall(self, color: str) -> bool:
        points = {point for point, owner in self.points.items() if owner == color}
        parents = {point: point for point in points}
        diagonals: dict[Point, int] = {}

        def root(point: Point) -> Point:
            while parents[point] != point:
                parents[point] = parents[parents[point]]
                point = parents[point]
            return point

        cycle_rank = 0
        for point in points:
            x, y = point
            for dx, dy in ((1, 0), (0, 1), (1, 1), (-1, 1)):
                other = (x + dx, y + dy)
                if other not in points or edge_inside(self.size, point, other, self.territories):
                    continue
                step = diagonal(point, other)
                if step is not None:
                    cell, direction = step
                    # Две допустимые диагонали означают свободную клетку
                    # с четырьмя углами своего цвета. Её можно обвести.
                    if diagonals.get(cell) == -direction:
                        return True
                    diagonals[cell] = direction
                first, second = root(point), root(other)
                if first == second:
                    cycle_rank += 1
                else:
                    parents[first] = second

        # После объединения каждая захваченная область занимает одну грань.
        # Цикл сверх этого числа ограждает доступную для захвата область.
        return cycle_rank > sum(old.color == color for old in self.territories)

    def _check_game_end(self) -> None:
        if len(self.points) < (self.size + 1) ** 2 or self._has_wall(self.turn):
            return
        other = opponent(self.turn)
        if self._has_wall(other):
            self._pass_turn()
            self.message = "Ход передан сопернику: у предыдущего игрока нет доступных стен."
        else:
            self._finish(NO_MOVES)

    def _complete_turn(self, message: str = "", *, bonus: bool = False) -> None:
        self.turn_number += 1
        if bonus:
            self.extra_turn = True
        else:
            self._pass_turn()
        self.message = message
        self._check_game_end()

    def skip_turn(self, message: str) -> None:
        self.cancel_turn()
        self._complete_turn(message)

    def _finish(self, message: str) -> None:
        self.cancel_turn()
        self.finish_offer = None
        self.extra_turn = False
        self.finished = True
        self.message = message

    def action(self, actor: str, name: str, point: Point | None = None) -> None:
        if self.finished:
            raise RuleError("Партия уже завершена.")
        if name in ("click", "cancel"):
            if actor != self.turn:
                raise RuleError("Сейчас ход соперника.")
            if name == "click" and point is not None:
                self.click(point)
            elif name == "cancel":
                self.cancel_turn()
            else:
                raise RuleError("Укажи координаты точки.")
        elif name == "offer":
            if self.finish_offer is not None:
                raise RuleError("Предложение завершить игру уже отправлено.")
            self.finish_offer = actor
        elif name in ("accept", "decline"):
            if self.finish_offer != opponent(actor):
                raise RuleError("На предложение отвечает второй игрок.")
            if name == "accept":
                self._finish("Партия завершена по согласию обоих игроков.")
            else:
                self.finish_offer = None
        else:
            raise RuleError("Неизвестное действие.")

    def score_mask(self, mask: int) -> int:
        # В API одно очко равно двум единицам. Объединяем обе половины
        # клада одного владельца до оценки целой клетки.
        score = mask.bit_count() // 2
        for x, y in self.treasures:
            parts = ((mask >> (4 * (y * self.size + x))) & 15).bit_count()
            score += (0, 0, 3, 3, 8)[parts]
        return score

    def scores(self) -> dict[str, int]:
        masks = {"B": 0, "R": 0}
        for area in self.territories:
            masks[area.color] |= area.mask
        return {color: self.score_mask(mask) for color, mask in masks.items()}

    def snapshot(self) -> dict:
        scores = self.scores()
        winner = None
        if self.finished:
            winner = ("draw" if scores["B"] == scores["R"]
                      else max(scores, key=scores.__getitem__))
        return {
            "size": self.size, "turn": self.turn, "points": [[*p, c] for p, c in self.points.items()],
            "extra_turn": self.extra_turn, "turn_number": self.turn_number,
            "treasures": sorted(self.treasures),
            "territories": [
                {
                    "color": old.color, "vertices": old.vertices,
                    **({"contours": old.contours} if old.contours else {}),
                }
                for old in self.territories
            ],
            "path": self.path.copy(), "pending_point": self.pending_point,
            "scores": scores, "finish_offer": self.finish_offer,
            "finished": self.finished, "winner": winner, "message": self.message,
        }
