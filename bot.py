"""Генерация ходов и три стратегии компьютера."""

from copy import copy
from random import choice, random

from game import Game, opponent
from judge import Point, Polygon, check_boundary, diagonal, edge_inside, edge_key, edges, polygon_mask

LEVELS = ("easy", "medium", "hard")
DIRECTIONS = ((1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1))
ANGLE = {offset: index for index, offset in enumerate(DIRECTIONS)}


def neighbors_of(point: Point):
    x, y = point
    return ((x + dx, y + dy) for dx, dy in DIRECTIONS)


def face_cycles(graph: dict[Point, set[Point]]):
    """Обход по рёбрам плоского графа. Мосты могут повторять вершину."""
    successor = {}
    for x, y in graph:
        around = sorted(graph[x, y], key=lambda p: ANGLE[p[0] - x, p[1] - y])
        for index, neighbor in enumerate(around):
            successor[neighbor, (x, y)] = (x, y), around[index - 1]
    while successor:
        current = next(iter(successor))
        path: list[Point] = []
        positions: dict[Point, int] = {}
        while current in successor:
            vertex = current[0]
            if vertex in positions:
                start = positions[vertex]
                if len(path) - start >= 3:
                    yield tuple(path[start:])
                for point in path[start:]:
                    del positions[point]
                del path[start:]
            positions[vertex] = len(path)
            path.append(vertex)
            current = successor.pop(current)
        start = positions[current[0]]
        if len(path) - start >= 3:
            yield tuple(path[start:])


def existing_walls(game: Game, own: set[Point]):
    graph: dict[Point, set[Point]] = {p: set() for p in own}
    diagonals = {}
    for a in sorted(own):
        for b in neighbors_of(a):
            if b <= a or b not in own or edge_inside(game.size, a, b, game.territories):
                continue
            step = diagonal(a, b)
            if step is not None:
                cell, direction = step
                if cell in diagonals:
                    x, y = cell
                    square = ((x, y), (x + 1, y), (x + 1, y + 1), (x, y + 1))
                    yield square
                    # Вторая диагональ может образовать собственный треугольник.
                    for corner in set(square) - {a, b}:
                        yield a, b, corner
                    continue
                diagonals[cell] = direction
            graph[a].add(b)
            graph[b].add(a)
    yield from face_cycles(graph)
    # У двух прилегающих захватов общая часть периметра исчезает.
    by_edge = {}
    for area in game.territories:
        if area.color != game.turn:
            continue
        adjacent = {by_edge[edge] for edge in area.wall if edge in by_edge}
        for other in adjacent:
            outline: dict[Point, set[Point]] = {}
            for a, b in area.wall ^ other.wall:
                outline.setdefault(a, set()).add(b)
                outline.setdefault(b, set()).add(a)
            yield from face_cycles(outline)
        by_edge.update(dict.fromkeys(area.wall, area))


def new_walls(point: Point, own: set[Point]):
    nearby = sorted(own.intersection(neighbors_of(point)))
    for i, a in enumerate(nearby):
        adjacent = set(neighbors_of(a))
        for b in nearby[i + 1:]:
            if b in adjacent:
                yield point, a, b
            for middle in sorted(adjacent.intersection(neighbors_of(b), own)):
                yield point, a, middle, b


def legal_walls(game: Game, polygons, points: dict[Point, str], seen: set) -> list[Polygon]:
    legal = []
    for wall in polygons:
        key = frozenset(edge_key(a, b) for a, b in edges(wall))
        if key in seen:
            continue
        seen.add(key)
        if check_boundary(game.size, points, game.territories, wall)[0] == "OK":
            legal.append(wall)
    return legal


def play_move(game: Game, move: Polygon) -> None:
    color = game.turn
    for point in (*move, move[0]):
        game.action(color, "click", point)


def simulate(game: Game, move: Polygon) -> Game:
    after = copy(game)
    after.points = game.points.copy()
    after.path = []
    play_move(after, move)
    return after


def move_candidates(game: Game, include_new: bool) -> list[Polygon]:
    color = game.turn
    own = {point for point, owner in game.points.items() if owner == color}
    free = [(x, y) for y in range(game.size + 1) for x in range(game.size + 1)
            if (x, y) not in game.points]
    walls = legal_walls(game, existing_walls(game, own), game.points, set())
    if include_new:
        # Ограничиваем число позиций для поиска стен через новую точку.
        supported = sorted(free, key=lambda p: -sum(n in own for n in neighbors_of(p)))[:14]
        points = game.points.copy()
        seen: set = set()
        for point in supported:
            points[point] = color
            walls.extend(legal_walls(game, new_walls(point, own), points, seen))
            del points[point]
    return [(point,) for point in free] + walls


def position_value(game: Game, color: str) -> float:
    other = opponent(color)
    scores = game.scores()
    lead = scores[color] - scores[other]
    if game.finished and lead:
        return lead * 6 + (200 if lead > 0 else -200)
    own = {p for p, owner in game.points.items() if owner == color}
    enemy = game.points.keys() - own
    connections = sum(n in own for p in own for n in neighbors_of(p))
    connections -= sum(n in enemy for p in enemy for n in neighbors_of(p))
    return lead * 6 + (len(own) - len(enemy)) * 0.35 + connections * 0.08


def ranked_moves(game: Game, limit: int) -> list[tuple[float, Polygon, Game]]:
    color = game.turn
    center = game.size / 2
    own = {p for p, owner in game.points.items() if owner == color}

    def placement_priority(move: Polygon) -> float:
        x, y = move[0]
        support = sum(n in own for n in neighbors_of(move[0]))
        return support - (abs(x - center) + abs(y - center)) * 0.025

    moves = move_candidates(game, include_new=True)
    placements = sorted((m for m in moves if len(m) == 1), key=placement_priority, reverse=True)
    owned = enemy = 0
    for area in game.territories:
        if area.color == color:
            owned |= area.mask
        else:
            enemy |= area.mask

    def wall_priority(move: Polygon) -> int:
        mask = polygon_mask(game.size, move)
        return game.score_mask(owned | mask) - game.score_mask(enemy & ~mask)

    walls = sorted((m for m in moves if len(m) > 1), key=wall_priority, reverse=True)
    selected = placements[:6] + walls[:10]
    ranked = []
    for move in selected:
        after = simulate(game, move)
        value = position_value(after, color)
        if len(move) == 1:
            value += placement_priority(move) * 0.025
        ranked.append((value, move, after))
    return sorted(ranked, key=lambda item: item[0], reverse=True)[:limit]


def choose_move(game: Game, level: str) -> Polygon | None:
    if level == "easy":
        moves = move_candidates(game, include_new=False)
        free = [move for move in moves if len(move) == 1]
        walls = moves[len(free):]
        if walls and (not free or random() < 0.35):
            return choice(walls)
        return choice(free) if free else None

    ranked = ranked_moves(game, limit=1 if level == "medium" else 5)
    if not ranked:
        return None
    if level == "medium":
        return ranked[0][1]

    def look_ahead(candidate: tuple[float, Polygon, Game]) -> float:
        immediate, _, after = candidate
        if after.finished:
            return immediate
        replies = ranked_moves(after, limit=1)
        if not replies:
            return immediate
        # После первой стены следующий ход иногда снова принадлежит боту.
        future = position_value(replies[0][2], game.turn)
        return 0.3 * immediate + 0.7 * future

    return max(ranked, key=look_ahead)[1]
