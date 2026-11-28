"""Проверка границ. Этот файл можно отправить в Codeforces отдельно."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Tuple


Point = Tuple[int, int]
Polygon = Tuple[Point, ...]
Edge = Tuple[Point, Point]
TOP, RIGHT, BOTTOM, LEFT = range(4)


def edges(vertices: Polygon):
    return zip(vertices, vertices[1:] + vertices[:1])


def neighbors(a: Point, b: Point) -> bool:
    return max(abs(a[0] - b[0]), abs(a[1] - b[1])) == 1


def edge_key(a: Point, b: Point) -> Edge:
    return (a, b) if a < b else (b, a)


def diagonal(a: Point, b: Point) -> tuple[Point, int] | None:
    dx, dy = b[0] - a[0], b[1] - a[1]
    if dx and dy:
        return (min(a[0], b[0]), min(a[1], b[1])), dx * dy
    return None


def self_intersects(vertices: Polygon) -> bool:
    if len(set(vertices)) != len(vertices):
        return True

    # При единичных рёбрах только две диагонали одной клетки
    # могут пересечься вне вершин.
    diagonals: dict[Point, int] = {}
    for a, b in edges(vertices):
        step = diagonal(a, b)
        if step is not None:
            cell, direction = step
            if diagonals.get(cell) == -direction:
                return True
            diagonals[cell] = direction
    return False


def face(size: int, x: int, y: int, side: int) -> int:
    if 0 <= x < size and 0 <= y < size:
        return 1 << (4 * (y * size + x) + side)
    return 0


def adjacent_faces(size: int, a: Point, b: Point) -> tuple[int, ...]:
    """Пары треугольников по сторонам каждого участка ребра."""
    x, y = min(a[0], b[0]), min(a[1], b[1])
    if a[1] == b[1]:
        pairs = ((face(size, x, y - 1, BOTTOM), face(size, x, y, TOP)),)
    elif a[0] == b[0]:
        pairs = ((face(size, x - 1, y, RIGHT), face(size, x, y, LEFT)),)
    elif (a[0] - b[0]) * (a[1] - b[1]) > 0:
        pairs = ((face(size, x, y, TOP), face(size, x, y, LEFT)),
                 (face(size, x, y, BOTTOM), face(size, x, y, RIGHT)))
    else:
        pairs = ((face(size, x, y, TOP), face(size, x, y, RIGHT)),
                 (face(size, x, y, BOTTOM), face(size, x, y, LEFT)))
    return tuple(left | right for left, right in pairs if left and right)


def polygon_mask(size: int, vertices: Polygon) -> int:
    # В каждой клетке две диагонали выделяют четыре треугольника.
    # Их центры имеют целые координаты после умножения на 6.
    crossings: dict[int, list[int]] = {}
    for a, b in edges(vertices):
        if a[1] == b[1]:
            continue
        if a[1] > b[1]:
            a, b = b, a
        for offset in (1, 3, 5):
            y = 6 * a[1] + offset
            x = 6 * a[0] + (b[0] - a[0]) * offset
            crossings.setdefault(y, []).append(x)

    mask = 0
    probes = {1: ((3, TOP),), 3: ((1, LEFT), (5, RIGHT)), 5: ((3, BOTTOM),)}
    for y, intersections in crossings.items():
        intersections.sort()
        for start, end in zip(intersections[::2], intersections[1::2]):
            for offset, side in probes[y % 6]:
                first = (start - offset) // 6 + 1
                last = (end - 1 - offset) // 6
                for x in range(first, last + 1):
                    mask |= face(size, x, y // 6, side)
    return mask


def contains_point(size: int, mask: int, point: Point) -> bool:
    """Точка целочисленной сетки строго внутри, если окружена изнутри."""
    x, y = point
    if not (0 < x < size and 0 < y < size):
        return False
    surrounding = (
        face(size, x, y, TOP) | face(size, x, y, LEFT)
        | face(size, x - 1, y, TOP) | face(size, x - 1, y, RIGHT)
        | face(size, x - 1, y - 1, BOTTOM) | face(size, x - 1, y - 1, RIGHT)
        | face(size, x, y - 1, BOTTOM) | face(size, x, y - 1, LEFT)
    )
    return mask & surrounding == surrounding


@dataclass(frozen=True)
class Territory:
    color: str
    vertices: Polygon
    mask: int
    wall: frozenset[Edge]
    contours: tuple[Polygon, ...] = ()


def territory(size: int, color: str, vertices: Polygon) -> Territory:
    return Territory(color, vertices, polygon_mask(size, vertices),
                     frozenset(edge_key(a, b) for a, b in edges(vertices)))


def edge_inside(size: int, a: Point, b: Point, territories: list[Territory]) -> bool:
    return any(old.mask & pair == pair
               for pair in adjacent_faces(size, a, b) for old in territories)


def check_boundary(size: int, points: dict[Point, str], territories: list[Territory],
                   vertices: Polygon) -> tuple[str, list[int]]:
    if any(not neighbors(a, b) for a, b in edges(vertices)):
        return "Not neighbors", []
    if any(point not in points for point in vertices):
        return "No point", []
    if len({points[point] for point in vertices}) > 1:
        return "Different colors", []
    if len(vertices) < 3 or self_intersects(vertices):
        return "Self-intersection", []

    wall = frozenset(edge_key(a, b) for a, b in edges(vertices))
    if any(old.wall == wall for old in territories):
        return "Duplicate", []
    if any(edge_inside(size, a, b, territories) for a, b in edges(vertices)):
        return "Inside", []

    mask = polygon_mask(size, vertices)
    return "OK", [i for i, old in enumerate(territories) if old.mask & mask == old.mask]


def solve(data: bytes) -> str:
    values = iter(data.split())
    size = int(next(values))
    points = {
        (x, y): chr(color)
        for y in range(size + 1)
        for x, color in enumerate(next(values))
        if color != ord(".")
    }

    def read_polygon() -> Polygon:
        return tuple((int(next(values)), int(next(values))) for _ in range(int(next(values))))

    territories = []
    for _ in range(int(next(values))):
        vertices = read_polygon()
        territories.append(territory(size, points[vertices[0]], vertices))
    status, captured = check_boundary(size, points, territories, read_polygon())
    if status != "OK":
        return status + "\n"
    return "OK\n" + " ".join(str(index + 1) for index in captured) + "\n"


if __name__ == "__main__":
    sys.stdout.write(solve(sys.stdin.buffer.read()))
