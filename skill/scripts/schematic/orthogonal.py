"""Orthogonal multi-target search. Costs are in grid steps, not page coordinates."""

from collections import defaultdict
from heapq import heapify, heappop, heappush
from itertools import pairwise
from math import ceil, floor, inf

from layout import on, rotate, segments

GRID = 5
DIRS = ((1, 0), (0, 1), (-1, 0), (0, -1))


def tick(v):
    return GRID * round(v / GRID)


def up(v):
    return GRID * ceil(v / GRID)


def shift(point, dx, dy):
    return point[0] + dx, point[1] + dy


def move(point, angle, distance):
    return shift(point, *rotate(distance, 0, angle))


def extent(areas):
    a, b, c, d = zip(*areas)
    return min(a), min(b), max(c), max(d)


def grow(b, k):
    return b[0] - k, b[1] - k, b[2] + k, b[3] + k


def cells(a, b):
    x, y = a
    X, Y = b
    if x != X and y != Y:
        raise ValueError(("diagonal", a, b))
    for i in range(up(min(x, X)), floor(max(x, X)) + 1, GRID) if x != X else [x]:
        for j in range(up(min(y, Y)), floor(max(y, Y)) + 1, GRID) if y != Y else [y]:
            yield i, j


def compress(points):
    out = []
    for p in points:
        if out and out[-1] == p:
            continue
        if len(out) >= 2 and on(out[-1], out[-2], p):
            out.pop()
        out.append(p)
    return out


def escape(p, angle):
    """Preserve the exact terminal, including non-grid library coordinates."""
    q = move(p, angle, 2 * GRID)
    x, y = map(tick, q)
    return compress([p, (x, q[1]) if angle % 180 == 0 else (q[0], y), (x, y)])


def search(start, targets, boxes, wires, pins, net, limits, *, cross=18, blocked=(), starts=None, weight=1):
    """Existing trees are possible targets. Only pass through a straight segment at X."""
    targets = set(targets)
    seeds = set(starts) if starts is not None else {start}
    X0, Y0, X1, Y1 = limits
    deny = set(blocked)
    for a, b, c, d in boxes:
        for x in range(up(a - 2), floor(c + 2) + 1, GRID):
            for y in range(up(b - 2), floor(d + 2) + 1, GRID):
                deny.add((x, y))
    for point in pins:
        deny.add(tuple(point[:2]))
    barriers = {}
    density = defaultdict(int)
    for wire in wires:
        for a, b in segments(wire):
            axis = int(a[0] == b[0])
            for point in cells(a, b):
                if wire["net"] == net:
                    if point not in targets and point not in seeds:
                        deny.add(point)
                    continue
                if point in barriers or point in (a, b) or wire["label"]:
                    deny.add(point)
                barriers[point] = axis
                for sign in (-GRID, GRID):
                    density[shift(point, sign if axis else 0, 0 if axis else sign)] += 1
    targets -= deny | barriers.keys()
    seeds -= deny | barriers.keys()
    if not targets or not seeds:
        raise ValueError(("blocked terminals", net, start))
    x0, y0, x1, y1 = extent([(x, y, x, y) for x, y in targets])

    def distance(q):
        x, y = q
        return max(0, x0 - x, x - x1) + max(0, y0 - y, y - y1)

    queue = [(weight * distance(pt), 0, pt, -1) for pt in seeds]
    heapify(queue)
    costs = {(pt, -1): 0 for pt in seeds}
    prev = {}
    while queue:
        _, g, p, old = heappop(queue)
        if costs[p, old] != g:
            continue
        if p in targets:
            seq = [p]
            while (p, old) in prev:
                p, old = prev[p, old]
                seq.append(p)
            return compress(reversed(seq))
        for i, (dx, dy) in enumerate(DIRS):
            if old >= 0 and ((i - old) % 4 == 2 or (p in barriers and i != old)):
                continue
            q = x, y = shift(p, dx * GRID, dy * GRID)
            if not (X0 <= x <= X1 and Y0 <= y <= Y1) or q in deny or barriers.get(q) == i % 2:
                continue
            value = (
                g
                + GRID * (1 + (4 if i != old and old >= 0 else 0) + (cross if q in barriers else 0))
                + min(3, density[q])
            )
            if value < costs.get((q, i), inf):
                costs[q, i] = value
                prev[q, i] = p, old
                heappush(queue, (value + weight * distance(q), value, q, i))
    raise ValueError(("unroutable", net, start, limits))


def connect_tree(d, net, pins, extra=(), cross=18):
    """Route outward terminal escapes to a tree, preferring a short common trunk."""
    tips = []
    for pin in pins:
        a = d.pos(pin)
        tail = escape(a, d.pins[d.key(pin)][2])
        d.path(*tail, net=net)
        tips.append(tail[-1])
    tree = set(extra)
    if not tree:
        tree.add(tips.pop(0))
    boxes = [v["bbox"] for v in d.parts.values()]
    boxes += getattr(d, "reserved", [])
    # Reserve the full exit of terminals which do not yet have a connection.
    reserved = set()
    for k, (x, y, angle) in d.pins.items():
        if d.nets.get(k) == net:
            continue
        if any(on((x, y), a, b) for w in d.wires for a, b in segments(w)):
            continue
        reserved.update(cells((x, y), move((x, y), angle, GRID * 2)))
    limits = grow(extent(boxes + [(x, y, x, y) for x, y in list(tree) + tips]), 60)
    while tips:
        point = min(tips, key=lambda q: min(abs(q[0] - x) + abs(q[1] - y) for x, y in tree))
        tips.remove(point)
        if point in tree:
            continue
        path = search(
            point, tree, boxes, d.wires, d.pins.values(), net, limits, cross=cross, blocked=reserved
        )
        d.path(*path, net=net)
        for a, b in pairwise(path):
            tree.update(cells(a, b))
    d.require(*pins)
    return tree
