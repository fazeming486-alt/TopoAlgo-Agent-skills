"""Optional pin-relative, grid-locked sheet candidates for native rehearsal (Y up)."""

from collections import defaultdict
from math import ceil

from allocation8 import physical
from audit8 import validate
from dense8 import Tile, empty, flip, inline_pair, orientation, pose, textwidth
from layout import on
from packing8 import PAPER, append, extent


def grid(x):
    return int((x + 2.5) // 5) * 5


def up(x):
    return ceil(x / 5) * 5


def lock(b, src):
    """Use one axis mapping for terminals, entire polylines and marks. Never snap pins independently."""
    dst = empty()
    delta = {}
    for k, v in src["parts"].items():
        x, y = grid(v["x"]), grid(v["y"])
        delta[k] = x - v["x"], y - v["y"]
        rect, pins = pose(b.units[k], x, y, v["rotation"])
        dst["parts"][k] = dict(v, x=x, y=y, bbox=rect)
        for num, p in pins.items():
            key = k + "." + num
            old = src["pins"][key]
            if p != [grid(old[0]), grid(old[1]), old[2]]:
                raise ValueError(("off lattice pin", key, p))
            dst["pins"][key] = p
    for w in src["wires"]:
        points = []
        for u, v in w["points"]:
            point = [grid(u), grid(v)]
            if not points or point != points[-1]:
                points.append(point)
        if len(points) > 1:
            dst["wires"].append(dict(w, points=points))
    for m in src["marks"]:
        dst["marks"].append(dict(m, x=grid(m["x"]), y=grid(m["y"])))
    for v in src["texts"]:
        x, y, X, Y = v["bbox"]
        if v["kind"] == "net":
            dx, dy = next(
                (grid(m["x"]) - m["x"], grid(m["y"]) - m["y"])
                for m in src["marks"]
                if m["net"] == v["text"] and m["y"] + 1 == y and (m["x"] + 2 == x or m["x"] - 2 == X)
            )
        else:
            dx, dy = delta[v["owner"]]
        dst["texts"].append(dict(v, bbox=flip(v["bbox"], dx, dy)))
    for note in src["notes"]:
        item = next(t for t in dst["texts"] if t["kind"] == "note" and t["text"] == note["text"])
        dst["notes"].append(dict(note, rect=item["bbox"]))
    for key in ["families", "groups", "states"]:
        dst[key] = src[key]
    return dst


def centered(tile, paper):
    w, h = PAPER[paper]
    x, y, X, Y = extent(tile)
    dst = empty()
    dst["paper"] = paper
    append(dst, tile, grid((w - x - X) / 2), grid((h + 25 - y - Y) / 2))
    return dst


def associated(b, z):
    (core,) = [k for k in b.members[z] if k in b.core]
    if any(not inline_pair(b, k) for k in b.members[z] if k != core):
        raise ValueError("additional non-inline device")
    attachments = defaultdict(list)
    for k in b.members[z]:
        if k == core:
            continue
        if k in b.owner:
            p = b.owner[k]
            if b.pins[p] != core:
                raise ValueError(("unrelated owner", p))
            attachments[p].append(k)
            continue
        contacts = [q for q, n in b.tables[core].items() if n in b.by[k] - b.rails]
        if len(contacts) != 1:
            raise ValueError(("ambiguous signal", k, contacts))
        attachments[physical(core + "." + contacts[0])].append(k)
    return core, attachments


def interface(b, z):
    """Bundle series and shunt branches on *named* as well as anonymous signals."""
    k, attached = associated(b, z)
    a = orientation(b, k)
    links = defaultdict(list)
    banks = defaultdict(list)
    for p, refs in attached.items():
        n = b.expected[p]
        angle = next(t["rotation"] for t in b.units[k]["pins"] if t["pinNumber"] == p.rsplit(".", 1)[1])
        for ref in refs:
            if b.owner.get(ref) == p:
                banks[k, n, (angle + a) % 360].append(ref)
            elif (
                b.card[ref]["kind"] == "D"
                and b.by[ref] & b.returns
                or b.card[ref]["kind"] in ("R", "L")
                and not b.by[ref] & b.rails
            ):
                links[k, n].append(ref)
            else:
                raise ValueError(("not a protected series output", ref))
    tile = Tile(b, z)
    tile.core(k, links, banks, 7)
    if banks or links:
        raise ValueError("unrouted interface")
    return join_returns(b, z, k, lock(b, tile.d))


def facing_pair(b, z):
    """Two adjacent protected channels share a short return between their shunts."""
    k, attached = associated(b, z)
    if len(attached) != 2:
        raise ValueError("requires two branches")
    t = Tile(b, z)
    body = t.put(k, a=orientation(b, k))
    pins = t.d["pins"]
    order = sorted(attached, key=lambda p: -pins[p][1])
    (x1, y1, angle), (x2, y2, other) = [pins[p] for p in order]
    if x1 != x2 or angle != other or angle % 180:
        raise ValueError("not adjacent horizontal terminals")
    s = 1 if angle == 0 else -1
    center = grid((y1 + y2) / 2)
    launch = x1 + s * 90
    pad = up(max(50, (y1 - y2) / 2 + 15))
    shared = []
    for p, dy in zip(order, (1, -1)):
        x, y, _ = pins[p]
        n = b.expected[p]
        (d,) = [v for v in attached[p] if b.card[v]["kind"] == "D" and b.by[v] & b.returns]
        (r,) = [v for v in attached[p] if b.card[v]["kind"] in ("R", "L") and not b.by[v] & b.rails]
        line = center + dy * pad
        turn = x + s * 50
        branch = launch + s * max(40, up(textwidth(n) + 10))
        t.wire(n, (x, y), (turn, y), (turn, line), (branch, line))
        if not n.startswith("$"):
            t.mark(n, launch, line, s)
            # The mark must rest on a segment endpoint for native attributes.
            wire = t.d["wires"][-1]
            wire["points"].insert(-1, [launch, line])
        rect, end, external = t.along(r, n, branch, line, angle)
        t.describe(r, rect, s, False)
        t.lead(external, *end[:2], s, up(textwidth(external) + 10))
        t.wire(n, (launch, line), (launch, line - dy * 10))
        rect, end, ret = t.along(d, n, launch, line - dy * 10, 270 if dy == 1 else 90)
        t.describe(d, rect, -s)
        shared.append((ret, end))
        t.d["groups"].append([p] + [v + "." + q for v in [r, d] for q, m in b.tables[v].items() if m == n])
    if shared[0][0] != shared[1][0] or shared[0][1][1] <= center or shared[1][1][1] >= center:
        raise ValueError("different return domains or insufficient spacing")
    ret = shared[0][0]
    t.wire(ret, shared[0][1], shared[1][1])
    t.lead(ret, launch, center, s, 30)
    enclosure = {}
    for p, (x, y, ang) in list(pins.items()):
        if p.split(".")[0] != k or p in order or b.expected[p].startswith("!"):
            continue
        n = b.expected[p]
        if ang == angle and (y > y1 or y < y2):
            yy = center + (1 if y > y1 else -1) * (pad + 35)
            bend = x + 25 * s
            t.wire(n, (x, y), (bend, y), (bend, yy))
            t.lead(n, bend, yy, s, up(textwidth(n) + 20))
            if n in b.returns:
                enclosure[ang] = (bend, yy, n)
        elif ang % 180 and n in b.returns:
            if ang in enclosure:
                raise ValueError("multiple shell pairs")
            enclosure[ang] = (x, y, n)
        else:
            raise ValueError("unsupported extra terminal")
    if enclosure:
        if set(enclosure) != {angle, 90, 270} or len({v[2] for v in enclosure.values()}) != 1:
            raise ValueError("unpaired shield")
        ux, uy, n = enclosure[90]
        dx, dy, _ = enclosure[270]
        bend, cy, _ = enclosure[angle]
        if cy < uy + 5:
            raise ValueError("top shield clearance")
        outer = up(body[2] + 20) if s < 0 else -up(-body[0] + 20)
        t.wire(n, (bend, cy), (outer, cy), (outer, dy - 15), (dx, dy - 15), (dx, dy))
        t.wire(n, (ux, uy), (ux, cy))
    t.text(k, body[0], max(body[3], center + pad + 35) + 15, owner=k)
    t.text(b.card[k]["model"], body[0], min(body[1], center - pad - 35) - 15, owner=k)
    return lock(b, t.d)


def join_returns(b, z, k, d):
    # Coalesce stubs that can meet a local return bar without crossing signals.
    from copy import deepcopy

    from audit import edges

    def trim(item, mark):
        u, v = mark["x"], mark["y"]
        item["marks"].remove(mark)
        text = next(
            t
            for t in item["texts"]
            if t["kind"] == "net"
            and t["text"] == mark["net"]
            and t["bbox"][1] == v + 1
            and (t["bbox"][0] == u + 2 or t["bbox"][2] == u - 2)
        )
        item["texts"].remove(text)
        for wire in item["wires"]:
            pts = wire["points"]
            if len(pts) == 2 and pts[0] == [u, v] and pts[1][1] == v and u != pts[1][0]:
                if sum(on(pts[-1], a, c) for a, c, *_ in edges(item)) == 1:
                    item["wires"].remove(wire)
                    break

    def connect(n, drop, path):
        nonlocal d
        candidate = deepcopy(d)
        trim(candidate, drop)
        t = Tile(b, z)
        t.d = candidate
        t.wire(n, *path)
        try:
            for sheet in PAPER:
                try:
                    proof = validate(b, z, centered(candidate, sheet))
                    break
                except ValueError:
                    if sheet == list(PAPER)[-1]:
                        raise
            if not proof["crossings"]:
                d = candidate
        except ValueError:
            return

    x, y, X, Y = d["parts"][k]["bbox"]
    for n in sorted(b.returns):
        marks = [m for m in d["marks"] if m["net"] == n]
        rails = [
            (a, c)
            for a, c, n0, _ in edges(d)
            if n0 == n and a[0] == c[0] and abs(a[1] - c[1]) >= 60 and (a[0] < x - 70 or a[0] > X + 70)
        ]
        for m in marks:
            u, v = m["x"], m["y"]
            for a, c in rails:
                if m in d["marks"] and min(a[1], c[1]) < v < max(a[1], c[1]) and 0 < abs(a[0] - u) <= 230:
                    connect(n, m, [(u, v), (a[0], v)])
        # Shell pins above and below an interface can share one return down its vacant side.
        above = [m for m in marks if x <= m["x"] <= X and m["y"] > Y]
        below = [m for m in marks if x <= m["x"] <= X and m["y"] < y]
        if len(above) == len(below) == 1 and all(m in d["marks"] for m in above + below):
            top = above[0]
            bottom = below[0]
            side = up(X + 15)
            run = []
            for m in (top, bottom):
                v = m["y"]
                u = max(
                    [m["x"]]
                    + [a[0] for a, c, n0, _ in edges(d) if n0 == n and a[1] == v and x <= a[0] <= X]
                )
                run.append((u, v))
            connect(n, bottom, [run[0], (side, run[0][1]), (side, run[1][1]), run[1]])
    return d


def segmented(b, z, gap):
    """Group runs of common supply pins, stopping at intervening signals.
    Keep a named tap and its pull / filter branch on the very same conductor.
    """
    k, attached = associated(b, z)
    t = Tile(b, z)
    rect = t.put(k, a=orientation(b, k))
    t.text(k.replace("@", "."), rect[0], rect[3] + 12, owner=k)
    t.text(b.card[k]["model"], rect[0], rect[1] - 12, owner=k)
    exits = defaultdict(list)
    for key, (x, y, ang) in t.d["pins"].items():
        n = b.expected[physical(key)]
        if n.startswith("!"):
            continue
        if ang not in (0, 180):
            raise ValueError("non-horizontal escape")
        exits[1 if ang == 0 else -1].append((y, x, key, n))
    for s, rows in exits.items():
        runs = []
        for y, x, key, n in sorted(rows, reverse=True):
            if not runs or runs[-1][-1][-1] != n or runs[-1][-1][0] - y > gap or n not in b.rails:
                runs.append([])
            runs[-1].append((y, x, key, n))
        if gap > 0:
            # Interleaved rails may share short local buses. Stop at a signal.
            joined = []
            live = {}
            for run in runs:
                n = run[0][-1]
                if n not in b.rails:
                    live.clear()
                if n in live and live[n][-1][0] - run[0][0] <= gap:
                    live[n].extend(run)
                else:
                    joined.append(run)
                    if n in b.rails:
                        live[n] = run
            runs = joined
        width = up(max(textwidth(n) for *_, n in rows) + 20)
        edge = s * max(s * x for y, x, *_ in rows)
        bus = defaultdict(list)
        for group in runs:
            n = group[0][-1]
            x = edge + 30 * s
            tap = edge + s * (10 if n in b.returns else 20)
            for y, u, key, _ in group:
                t.wire(n, (u, y), (tap, y))
            t.wire(n, (tap, group[0][0]), (tap, group[-1][0]))
            y = next((v for v, _, key, _ in group if physical(key) in attached), group[len(group) // 2][0])
            t.wire(n, (tap, y), (x, y))
            companions = [r for _, _, key, _ in group for r in attached.pop(physical(key), [])]
            if len(group) > 1:
                t.d["groups"].append([key for _, _, key, _ in group])
            if not companions:
                t.lead(n, x, y, s, up(textwidth(n) + 12))
                continue
            anchor = x + s * width
            if n.startswith("$"):
                (ref,) = companions
                t.wire(n, (x, y), (anchor, y))
                bb, end, ret = t.along(ref, n, anchor, y, 0 if s == 1 else 180)
                t.describe(ref, bb, s, False)
                t.lead(ret, *end[:2], s, up(textwidth(ret) + 10))
                continue
            t.wire(n, (x, y), (anchor, y))
            t.mark(n, x, y, s)
            cap = [c for c in companions if b.card[c]["kind"] == "C" and b.by[c] & b.returns]
            pull = [c for c in companions if b.card[c]["kind"] == "R" and b.by[c] & b.rails]
            if len(cap) + len(pull) != len(companions) or len(pull) > 1:
                raise ValueError(("unsupported tap", companions))
            if cap and n in b.rails:
                if pull:
                    raise ValueError("mixed rail and signal")
                # bank() provides its own supply name. Keep one label per island.
                t.d["marks"].pop()
                t.d["texts"].pop()
                t.bank(cap, n, anchor, y, s, 7)
                continue
            if cap:
                (c,) = cap
                t.wire(n, (anchor, y), (anchor, y - 10))
                bb, end, ret = t.along(c, n, anchor, y - 10, 270)
                t.describe(c, bb, s)
                t.wire(ret, end, (end[0], end[1] - 10))
                t.lead(ret, end[0], end[1] - 10, -s, 30)
            if pull:
                (r,) = pull
                ax = anchor + 50 * s
                t.wire(n, (anchor, y), (ax, y))
                bb, end, rail = t.along(r, n, ax, y, 0 if s == 1 else 180)
                t.describe(r, bb, s, False)
                bus[rail].append(end)
        for n, pts in bus.items():
            outer = s * max(s * p[0] for p in pts) + 20 * s
            for p in pts:
                t.wire(n, p, (outer, p[1]))
            t.wire(n, (outer, pts[0][1]), (outer, pts[-1][1]))
            t.lead(n, outer, pts[0][1], s, up(textwidth(n) + 10))
    if attached:
        raise ValueError("unserved connection")
    return lock(b, t.d)


def score(d, proof):
    return [
        len(proof["crossings"]),
        len(d["marks"]),
        sum(len(w["points"]) - 2 for w in d["wires"]),
        sum(
            abs(a[0] - c[0]) + abs(a[1] - c[1])
            for w in d["wires"]
            for a, c in zip(w["points"], w["points"][1:])
        ),
    ]


def show_values(b, z, d, descriptions):
    # Catalog-derived captions are separate from the electrical Value property.
    t = Tile(b, z)
    t.d = d
    for k, v in d["parts"].items():
        key = b.card[k]["code"]
        extra = descriptions.get(key)
        if not extra or b.card[k]["value"] or b.card[k]["kind"] != "R":
            continue
        if not inline_pair(b, k):
            raise ValueError(("not an inline resistor", k))
        rect = v["bbox"]
        x, y, X, Y = rect
        if any(v["rotation"] % 180 != p["rotation"] % 180 for p in b.units[k]["pins"]):
            raise ValueError(("need vertical caption placement", k))
        t.text(extra["caption"], (x + X) / 2, y - 6, 0, owner=k)


def fit_frame(d, frame):
    """Translate the intact sheet on the common lattice. No scaling or clipping."""
    from audit import edges
    from layout import bounds, box, intersects

    size = PAPER[d["paper"]]
    if tuple(box(frame["sheet"]["bbox"])) != (0, 0, *size):
        raise ValueError(("frame mismatch", d["paper"]))
    zones = [box(k["bbox"]) for k in frame["keepouts"] if k["hard"]]
    zones.append([size[0] - 430, 0, size[0], 72])
    x, y, X, Y = box(frame["sheet"].get("innerBBox") or frame["sheet"]["bbox"])
    x, y, X, Y = max(15, x + 5), max(15, y + 5), min(X - 5, size[0] - 15), min(Y - 5, size[1] - 35)
    left, low, right, high = extent(d)
    objects = [p["bbox"] for p in [*d["parts"].values(), *d["texts"]]]
    objects.extend(bounds(a, c) for a, c, _, _ in edges(d))
    objects.extend([u - 4, v - 4, u + 4, v + 4] for u, v, _ in d["pins"].values())

    def allowed(dx, dy):
        for a, c, h, j in zones:
            translated = [a - dx, c - dy, h - dx, j - dy]
            if any(intersects(r, translated, 8) for r in objects):
                return False
        return True

    # A minimum-distance translation lies at an obstacle edge or at the origin.
    xs = {0, up(x - left), -up(right - X)}
    ys = {0, up(y - low), -up(high - Y)}
    for a, c, h, j in zones:
        for u, v, w, t in objects:
            xs.update((-up(w - a + 9), up(h - u + 9)))
            ys.update((-up(t - c + 9), up(j - v + 9)))
    options = sorted(
        (dx * dx + dy * dy, dx, dy)
        for dx in xs
        for dy in ys
        if x <= left + dx and right + dx <= X and y <= low + dy and high + dy <= Y
    )
    for _, dx, dy in options:
        if allowed(dx, dy):
            dst = empty()
            dst["paper"] = d["paper"]
            append(dst, d, dx, dy)
            dst["frameOffset"] = [dx, dy]
            return dst
    raise ValueError("no translation clears inner frame and title")


def search(b, z, descriptions=None, frame=None):
    attempts = []
    good = []
    for name, make in [("paired shunts", facing_pair), ("interface", interface)] + [
        ("segmented-" + str(gap), lambda b, z, g=gap: segmented(b, z, g)) for gap in (0, 40, 125, 250)
    ]:
        try:
            tile = make(b, z)
        except (ValueError, StopIteration) as error:
            attempts.append(dict(method=name, error=str(error)))
            continue
        paper = b.pages[z].get("paper", b.doc.get("paper", "auto"))
        for paper in PAPER if paper == "auto" else [paper]:
            try:
                d = centered(tile, paper)
                show_values(b, z, d, descriptions or {})
                if frame is not None:
                    d = fit_frame(d, frame)
                proof = validate(b, z, d)
                rank = score(d, proof)
                good.append((rank, d))
                attempts.append(dict(method=name, paper=paper, score=rank))
                break
            except ValueError as error:
                attempts.append(dict(method=name, paper=paper, error=str(error)))
    return min(good, key=lambda t: (t[0][0] * 0.8 + t[0][1], *t[0])) if good else None, attempts
