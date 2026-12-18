"""Compose complete, independently measured pin-relative tiles. No scaling."""

from collections import defaultdict

from dense8 import Tile, empty, flip, inline_pair, orientation
from layout import bounds, intersects

PAPER = {"A4": (1170, 825), "A3": (1655, 1170)}


def bars(b, z, loose, cols):
    if cols >= 4:
        for n in sorted(b.rails, key=lambda n: (n in b.returns, n)):
            group = [k for k in loose if n in b.by[k] and all(not m.startswith("$") for m in b.by[k])]
            if len(group) < 2:
                continue
            for i in range(0, len(group), 9):
                subset = group[i : i + 9]
                if len(subset) < 2:
                    continue
                tile = Tile(b, z)
                tile.railbank(subset, n)
                yield tile.d
                for k in subset:
                    loose.remove(k)
    for i in range(0, len(loose), 8):
        tile = Tile(b, z)
        tile.loose(loose[i : i + 8])
        yield tile.d


def blocks(b, z, cols):
    members = b.members[z]
    cores = [k for k in members if k in b.core or not inline_pair(b, k)]
    floating = [k for k in members if k not in cores]
    links = defaultdict(list)
    banks = defaultdict(list)
    loose = []
    by = defaultdict(list)
    for k in cores:
        for p in b.units[k]["pins"]:
            n = b.tables[k][p["pinNumber"]]
            by[n].append((k, p))
    for k in floating:
        ns = b.by[k]
        if k in b.owner and ns & b.returns and ns & (b.rails - b.returns):
            p = b.owner[k]
            key = b.pins[p]
            n = b.expected[p]
            angle = next(
                t["rotation"] for t in b.units[key]["pins"] if t["pinNumber"] == p.rsplit(".", 1)[1]
            )
            angle = (angle + orientation(b, key)) % 360
            if key in cores:
                banks[key, n, angle].append(k)
                continue
        anon = [n for n in ns if n.startswith("$")]
        if anon:
            if len(anon) != 1 or not by[anon[0]]:
                raise ValueError(("anonymous series or unanchored branch", k, anon))
            n = anon[0]
            links[by[n][0][0], n].append(k)
        else:
            loose.append(k)
    for k in list(loose):
        ns = b.by[k]
        options = [
            (c, n)
            for n in sorted(ns - b.rails)
            for c, p in by[n]
            if p["rotation"] % 180 == 0 and not links.get((c, n))
        ]
        if len(options) == 1 and (not ns & b.rails or (b.card[k]["kind"] == "D" and any(links.values()))):
            links[options[0]].append(k)
            loose.remove(k)
    for k in cores:
        tile = Tile(b, z)
        tile.core(k, links, banks, cols)
        yield tile.d
    if links or banks:
        raise ValueError(("no eligible exit", list(links), list(banks)))
    yield from bars(b, z, loose, cols)


def extent(d):
    boxes = [q["bbox"] for q in [*d["parts"].values(), *d["texts"]]]
    pts = [pt for w in d["wires"] for pt in w["points"]] + list(d["pins"].values())
    boxes += [[x - 4, y - 4, x + 4, y + 4] for x, y, *_ in pts]
    return [
        min(x[0] for x in boxes),
        min(x[1] for x in boxes),
        max(x[2] for x in boxes),
        max(x[3] for x in boxes),
    ]


def append(d, t, x, y):
    # Match pose()/flip() precision on every translation, including a second
    # page-centering pass. Keep the electrical equality check exact.
    def pt(p):
        return [round(p[0] + x, 6), round(p[1] + y, 6), *p[2:]]

    for k, v in t["parts"].items():
        d["parts"][k] = dict(v, x=round(v["x"] + x, 6), y=round(v["y"] + y, 6), bbox=flip(v["bbox"], x, y))
    d["pins"].update({k: pt(v) for k, v in t["pins"].items()})
    d["states"].update(t["states"])
    d["groups"] += t["groups"]
    d["families"] += t["families"]
    for w in t["wires"]:
        d["wires"].append(dict(w, points=[pt(p) for p in w["points"]]))
    for m in t["marks"]:
        d["marks"].append(dict(m, x=round(x + m["x"], 6), y=round(y + m["y"], 6)))
    for m in t["texts"]:
        d["texts"].append(dict(m, bbox=flip(m["bbox"], x, y)))
    for m in t["notes"]:
        d["notes"].append(dict(m, rect=flip(m["rect"], x, y)))


def place(tiles, paper, variant):
    w, h = PAPER[paper]
    d = empty()
    d["paper"] = paper
    locked = [[w - 430, 0, w, 72]]
    seq = [(extent(tile), tile) for tile in tiles]
    if variant:
        seq.sort(key=lambda v: v[0][3] - v[0][1], reverse=True)
    for (l, b, r, t), tile in seq:
        xs = {20} | {q[2] + 24 for q in locked}
        ys = {h - 44} | {q[1] - 24 for q in locked}
        found = False
        for top in sorted(ys, reverse=True):
            for x in sorted(xs):
                rect = [x, top - t + b, x + r - l, top]
                if rect[1] < 16 or rect[2] > w - 16 or any(intersects(rect, q, 10) for q in locked[1:]):
                    continue
                if intersects(rect, locked[0], 4):
                    from audit import edges

                    small = [q["bbox"] for q in [*tile["parts"].values(), *tile["texts"]]] + [
                        bounds(u, v) for u, v, *_ in edges(tile)
                    ]
                    if any(intersects(flip(q, x - l, top - t), locked[0], 4) for q in small):
                        continue
                locked.append(rect)
                append(d, tile, x - l, top - t)
                found = True
                break
            if found:
                break
        if not found:
            raise ValueError(("capacity", paper, round(r - l), round(t - b)))
    a, v, c, u = extent(d)
    dx = round((w - c - a) / 2)
    dy = min(0, round((h + 30 - u - v) / 2))
    for x, y in [(dx, dy), (dx, 0)]:
        if v + y > 88 or c + x < w - 448:
            shifted = empty()
            shifted["paper"] = paper
            append(shifted, d, x, y)
            return shifted
    return d


def plan(b, z, alternatives=None):
    from audit8 import validate

    preference = b.pages[z].get("paper", b.doc.get("paper", "auto"))
    tries = []
    choices = []
    from itertools import product

    from clusters8 import fallback

    cache = {}
    papers = list(PAPER) if preference == "auto" else [preference]
    for paper, policy in product(papers, (blocks, fallback)):
        seen = set()
        for cols in (10, 7, 12, 5, 4, 3):
            try:
                if (policy, cols) not in cache:
                    cache[policy, cols] = list(policy(b, z, cols))
                tiles = cache[policy, cols]
            except ValueError as e:
                tries.append(dict(policy=policy.__name__, paper=paper, cols=cols, reason=str(e)))
                break
            for mode in (0, 1):
                try:
                    d = place(tiles, paper, mode)
                    key = tuple((k, v["x"], v["y"]) for k, v in d["parts"].items())
                    if key in seen:
                        continue
                    seen.add(key)
                    stats = validate(b, z, d)
                    rank = [
                        len(stats["crossings"]),
                        len(d["marks"]),
                        sum(len(w["points"]) - 2 for w in d["wires"]),
                        sum(
                            abs(x[0] - y[0]) + abs(x[1] - y[1])
                            for w in d["wires"]
                            for x, y in zip(w["points"], w["points"][1:])
                        ),
                    ]
                    tries.append(
                        dict(policy=policy.__name__, paper=paper, cols=cols, order=mode, score=rank)
                    )
                    choices.append((rank, d, len(tries) - 1))
                except ValueError as e:
                    tries.append(
                        dict(
                            policy=policy.__name__, paper=paper, cols=cols, order=mode, reason=str(e)[:340]
                        )
                    )
        if choices:
            score, d, i = min(choices, key=lambda q: q[0])
            if alternatives is not None:
                for alt, item, idx in sorted(choices, key=lambda q: q[0]):
                    if idx == i:
                        continue
                    alternatives.append((alt, item, idx))
                    if len(alternatives) == 2:
                        break
            return d, dict(selected=i, attempts=tries, score=score)
    return None, dict(attempts=tries)
