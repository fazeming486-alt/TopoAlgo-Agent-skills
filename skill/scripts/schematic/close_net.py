"""Complete partially seeded trees without changing a committed trunk or floating labels."""

from collections import defaultdict
from itertools import pairwise

from audit import islands
from geometry import flag_area, flag_caption
from layout import on, segments
from orthogonal import cells, escape, extent, grow, search


def complete(d):
    seeded = len(d.wires)
    for k, p in d.pins.items():
        n = d.nets.get(k)
        if not n:
            continue
        if any(on(p[:2], a, b) for w in d.wires if w["net"] == n for a, b in segments(w)):
            continue
        # Adjacent, opposing pins can be closer than a normal two-grid escape.
        # Stop at the facing terminal rather than creating a stub behind it.
        tail = escape(p[:2], p[2])
        nearby = [(q, t) for q, t in d.pins.items() if q != k and on(t[:2], tail[0], tail[1])]
        if nearby:
            q, t = min(nearby, key=lambda item: abs(p[0] - item[1][0]) + abs(p[1] - item[1][1]))
            if d.nets.get(q) != n or (t[2] - p[2]) % 360 != 180 or tuple(t[:2]) == tuple(p[:2]):
                raise ValueError(("obstructed pin escape", k, q))
            d.path(tuple(p[:2]), tuple(t[:2]), net=n)
        else:
            d.path(*tail, net=n)

    def runs():
        return [(a, b, w["net"], i) for i, w in enumerate(d.wires) for a, b in segments(w)]

    lines = runs()
    ids, xx = islands(lines)
    by = defaultdict(lambda: defaultdict(set))
    avoid = {tuple(pt[:2]) for pt in d.pins.values()}
    for q in d.marks:
        avoid.add((q["x"], q["y"]))
    for i, j in xx:
        avoid.update(set(cells(*lines[i][:2])) & set(cells(*lines[j][:2])))
    for rid, (a, b, n, i) in zip(ids, lines):
        points = set(cells(a, b))
        if i >= seeded:
            points = {tuple(b)}
        if d.wires[i]["label"]:
            points = {tuple(a)}
        by[n][rid] |= points - avoid
    boxes = [q["bbox"] for q in d.parts.values()] + list(d.reserved)
    boxes += [area for q in d.marks for area in (flag_caption(q), flag_area(q))]
    limits = grow(extent(boxes), 50)
    for n in sorted(by, key=lambda n: (n == d.common, len(by[n]), n)):
        components = list(by[n].values())
        if len(components) <= 1:
            continue
        if n == d.common:
            # A component with a separate ground port may remain its own island.
            rooted = set()
            for mark in d.marks:
                if mark["net"] != n:
                    continue
                for r, (a, b, net, i) in zip(ids, lines):
                    if net == n and on((mark["x"], mark["y"]), a, b):
                        rooted.add(r)
            components = [pts for k, pts in by[n].items() if k not in rooted]
            if rooted:
                components.append(set.union(*(by[n][k] for k in rooted)))
        while len(components) > 1:
            if not all(components):
                raise ValueError(("no attachment site", n))
            _, i, j, x, y = min(
                (abs(x - u) + abs(y - v), i, j, x, y)
                for i, points in enumerate(components)
                for j, target in enumerate(components)
                if i != j
                for x, y in points
                for u, v in target
            )
            target = components[j]
            start = x, y
            seq = search(
                start, target, boxes, d.wires, d.pins.values(), n, limits, cross=12 + d.variation * 3
            )
            d.path(*seq, net=n)
            network = target | components[i]
            for a, b in pairwise(seq):
                network.update(cells(a, b))
            components = [r for k, r in enumerate(components) if k not in (i, j)] + [network]
    return d
