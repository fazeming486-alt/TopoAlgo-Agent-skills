"""Decompose at named interfaces. Keep anonymous nodes inside a physical routing tile."""

from collections import defaultdict

from audit import edges
from catalogue import number_key
from dense8 import Tile, inline_pair, orientation
from orthogonal import cells, escape, grow, search, up
from packing8 import append, extent


def components(b, z):
    pending = set(b.members[z])
    adj = defaultdict(set)
    for k in pending:
        for n in b.by[k]:
            if n.startswith("$"):
                adj[k].update(b.nets[n])
        if k in b.owner:
            owner = b.pins[b.owner[k]]
            adj[k].add(owner)
            adj[owner].add(k)
    for k in b.members[z]:
        if k not in pending:
            continue
        cluster = {k}
        pending.remove(k)
        stack = [k]
        while stack:
            q = stack.pop()
            for m in sorted(adj[q] & pending):
                cluster.add(m)
                stack.append(m)
                pending.remove(m)
        yield sorted(cluster, key=lambda s: (-len(b.tables[s]), number_key(s)))


def route(tile):
    d = tile.d
    missing = defaultdict(list)
    for key, p in d["pins"].items():
        k, q = key.rsplit(".", 1)
        n = tile.b.tables[k][q]
        if n.startswith("$"):
            missing[n].append(key)
    for n, ps in missing.items():
        if len(ps) < 2:
            raise ValueError(("anonymous endpoint", n))
        for k in ps:
            p = d["pins"][k]
            if not any(n == m and tuple(p[:2]) in (a, c) for a, c, m, _ in edges(d)):
                tile.wire(n, *escape(tuple(p[:2]), p[2]))
        d["groups"].append(ps)
    if not missing:
        return
    boxes = [o["bbox"] for o in [*d["parts"].values(), *d["texts"]]]
    from audit8 import pin_stems

    boxes.extend(stem for k, pt, stem in pin_stems(d))
    limits = grow(extent(d), 65)
    # Keep off-grid corners and actual contacts out of the search corridors.
    for w in d["wires"]:
        for x, y in w["points"][1:-1]:
            boxes.append((x - 1, y - 1, x + 1, y + 1))
    for x, y, _ in d["pins"].values():
        boxes.append((x - 1, y - 1, x + 1, y + 1))
    from audit import islands

    for n, ps in sorted(missing.items(), key=lambda q: -len(q[1])):
        for _ in range(len(ps)):
            lines = edges(d)
            ids, _ = islands(lines)
            comp = defaultdict(set)
            for i, (a, c, m, _) in zip(ids, lines):
                if n == m:
                    comp[i].update(cells(a, c))
            if len(comp) == 1:
                break
            vs = sorted(comp.values(), key=lambda pts: -len(pts))
            targets = vs[0]
            starts = set.union(*vs[1:])
            path = search(
                None,
                targets,
                boxes,
                d["wires"],
                d["pins"].values(),
                n,
                limits,
                starts=starts,
                weight=1.2,
                cross=14,
            )
            tile.wire(n, *path)
        else:
            raise ValueError(("network not joined", n))


def group_tile(b, z, group, cols):
    t = Tile(b, z)
    main = group[0]
    comps = [k for k in group if not inline_pair(b, k) or k == main]
    banks = defaultdict(list)
    passives = []
    for k in group:
        if k in comps:
            continue
        if k in b.owner and b.by[k] & b.returns:
            p = b.owner[k]
            key = b.pins[p]
            theta = next(
                pin["rotation"] for pin in b.units[key]["pins"] if pin["pinNumber"] == p.rsplit(".", 1)[1]
            )
            theta = (theta + orientation(b, key)) % 360
            if key in comps:
                banks[key, b.expected[p], theta].append(k)
                continue
        passives.append(k)
    last = 0
    for i, k in enumerate(comps):
        temp = Tile(b, z)
        temp.core(k, {}, banks, cols)
        x, y, X, Y = extent(temp.d)
        append(t.d, temp.d, up(last - x) if i else 0, 0)
        last = extent(t.d)[2] + (35 if cols <= 5 else 100)
    if banks:
        raise ValueError("unserved owner branch")
    targets = defaultdict(list)
    for key, p in t.d["pins"].items():
        k, q = key.rsplit(".", 1)
        n = b.tables[k][q]
        if n.startswith("$"):
            targets[n].append(p)
    areas = extent(t.d)
    columns = defaultdict(list)
    for i, k in enumerate(passives):
        nets = sorted(b.by[k])
        n = next((v for v in nets if v in targets), nets[0])
        x, y, a = targets.get(n, [(0, -i * 50, 0)])[0]
        sign = -1 if a == 180 or (a % 180 == 90 and x < 0) else 1
        columns[sign].append((y, k, n))
    for s, items in columns.items():
        # Stack branch terminals in the order of the associated core pins.
        x0 = up(areas[2 if s == 1 else 0]) + s * (25 if cols <= 5 else 60)
        slots = []
        ys = []
        for y, k, n in sorted(items, reverse=True):
            ys.append(y)
            slots.append(y if not slots else min(y, slots[-1] - (42 if cols <= 5 else 50)))
        shift = up(sum(y - yy for y, yy in zip(ys, slots)) / len(items))
        for (_, k, n), yy in zip(sorted(items, reverse=True), slots):
            y = up(yy) + shift
            rect, tail, other = t.along(k, n, x0, y, 0 if s == 1 else 180)
            t.describe(k, rect, 1, False)
            if not n.startswith("$"):
                t.lead(n, x0, y, -s)
            if not other.startswith("$"):
                t.lead(other, tail[0], tail[1], s)
    route(t)
    return t.d


def fallback(b, z, cols):
    loose = []
    for group in components(b, z):
        if len(group) == 1 and inline_pair(b, group[0]):
            loose += group
            continue
        yield group_tile(b, z, group, cols)
    from packing8 import bars

    yield from bars(b, z, loose, cols)
