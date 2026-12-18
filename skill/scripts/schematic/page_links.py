"""Route declared adjacent links on measured geometry, with separate physical verification."""

from collections import defaultdict
from itertools import pairwise

from audit import contains, edges, islands
from layout import bounds, intersects, on
from orthogonal import tick, up
from readability import obstacles


def check_links(agent, p):
    errors = []
    for title, group in agent["sections"].items():
        rects = [p["frames"][z]["rect"] for z in group]
        if any(p["frames"][z].get("outline", True) for z in group):
            errors.append(["section-closed", title])
        if any(r[3] > rects[0][3] or (r[3] == rects[0][3] and r[0] < rects[0][0]) for r in rects):
            errors.append(["heading-order", title])
    lines = edges(p)
    roots, _ = islands(lines)

    def hits(pin):
        return {root for root, (a, b, *_) in zip(roots, lines) if on(p["pins"][pin][:2], a, b)}

    for link in agent["links"]:
        a, b = link["pins"]
        z, k = link["zones"]
        if p["frames"][z]["rect"][2] >= p["frames"][k]["rect"][0]:
            errors.append(["link-order", a, b])
        if not hits(a) & hits(b):
            errors.append(["broken-link", a, b, link["net"]])
    return errors


def single(seq, kind):
    items = list(seq)
    if len(items) != 1:
        raise ValueError((kind, len(items)))
    return items[0]


def trim_inputs(agent, z, p, rect):
    """Reclaim only the free end of an incoming label that the link replaces.

    Local audit ran with the full name. A shortened receiver cannot stand alone:
    connect must consume it and the page audit must find the actual pin pair.
    """
    incoming = {link["net"] for link in agent["links"] if link["zones"][1] == z and not link["power"]}
    if not incoming:
        return rect
    for w in p["wires"]:
        if w["net"] not in incoming or not w["label"] or len(w["points"]) != 2:
            continue
        a, b = w["points"]
        if b[0] >= a[0] or b[1] != a[1]:
            continue
        # Leave every tee, pin and existing crossing intact.
        xs = [a[0]]
        for other in p["wires"]:
            if w is other:
                continue
            for u, v in pairwise(other["points"]):
                if intersects(bounds(a, b), bounds(u, v)):
                    xs.append(min(u[0], v[0]))
        xs.extend(pt[0] for pt in p["pins"].values() if on(pt[:2], a, b))
        xs.extend(m["x"] for m in p["marks"] if on((m["x"], m["y"]), a, b))
        w["points"] = [a, (max(b[0], min(xs) - 15), a[1])]
        w["label"] = False
        w["receiver"] = True
    occupied = obstacles(p) + [v["rect"] for v in p.get("notes", [])]
    left = min(
        [r[0] for r in occupied]
        + [pt[0] - 3 for pt in p["pins"].values()]
        + [pt[0] - 1 for wire in p["wires"] for pt in wire["points"]]
    )
    return [max(rect[0], -up(-left)), *rect[1:]]


def horizontal_offsets(agent, choices, rects):
    """Move one-sided peripherals toward the connected side, within their measured slack."""
    offsets = {}
    if agent.get("compact"):
        for z, local in choices.items():
            sides = {link["zones"].index(z) for link in agent["links"] if z in link["zones"]}
            if len(sides) == 1:
                spare = rects[z][2] - rects[z][0] - local["w"]
                offsets[z] = (1 if sides == {0} else -1) * max(0, spare // 10 * 5)
    return offsets


def bus_end(local, pin, side):
    """Require a direct branch down to the outer endpoint of a horizontal bus."""
    taps = {
        tuple(pt)
        for w in local
        if on(pin, *w["points"])
        for pt in w["points"]
        if pt[0] == pin[0] and pt[1] < pin[1]
    }
    bus = single(
        (
            w
            for w in local
            if w["points"][0][1] == w["points"][1][1] and tuple(sorted(w["points"])[1 - side]) in taps
        ),
        "return bus end",
    )
    return tuple(sorted(bus["points"])[1 - side]), bus


def terminal(p, link, side):
    z = link["zones"][side]
    n = link["net"]
    local = [w for w in p["wires"] if w["zone"] == z and w["net"] == n and not w.get("interzone")]
    if not link["power"]:
        port = single(
            (w for w in local if w["label"] or (side and w.get("receiver"))), "expected one visible stub"
        )
        a, b = port["points"]
        if a[1] != b[1] or (b[0] - a[0]) * (-1 if side else 1) <= 0:
            raise ValueError(("stub faces away", z, n))
        return tuple(b), port, None

    # Start at the far end of the coil lead. Enter at the supply pin's
    # outer tap or a bank's top bus. Only a dedicated flag lead can be retired.
    pin = p["pins"][link["pins"][side]][:2]
    if link["returnBus"]:
        base, bus = bus_end(local, pin, side)
        for m in p["marks"]:
            if m["zone"] != z or m["net"] != n or m["kind"] != "ground":
                continue
            tip = (m["x"], m["y"])
            for w in local:
                if tip in map(tuple, w["points"]) and any(on(q, *bus["points"]) for q in w["points"]):
                    return base, w, m
        return base, None, None
    mark = single(
        (m for m in p["marks"] if m["zone"] == z and m["net"] == n and m["kind"] == "power"), "power tap"
    )
    tip = (mark["x"], mark["y"])
    lead = single((w for w in local if tip in map(tuple, w["points"])), "flag lead")
    base = next(tuple(pt) for pt in lead["points"] if tuple(pt) != tip)
    horizontal = [w for w in local if w["points"][0][1] == w["points"][1][1] and on(base, *w["points"])]
    if not side and p["pins"][link["pins"][side]][2] == 0:
        base = single(
            (
                tuple(q)
                for w in local
                for q in w["points"]
                if on(pin, *w["points"]) and q[1] == pin[1] and q[0] > pin[0]
            ),
            "right-facing supply output",
        )
    elif horizontal:
        base = tuple(sorted(single(horizontal, "supply bus")["points"])[1 - side])
    return base, lead, mark


def align_signals(levels, ranges):
    """Minimize vertical detours and pairs of elbows across each signal tree.

    A state is one translation of an entire zone. All the wires of a bus
    contribute to that same state, including parent and child connections.
    """
    adjacent = defaultdict(lambda: defaultdict(list))
    for z, k, delta in levels:
        adjacent[z][k].append(delta)
        adjacent[k][z].append(-delta)

    result = {}
    for root in adjacent:
        if root in result:
            continue
        order = [root]
        parent = {root: None}
        for z in order:
            for k in adjacent[z]:
                if k not in parent:
                    parent[k] = z
                    order.append(k)
                elif parent[z] != k:
                    # The existing relaxation supports cyclic groups.
                    return None
        costs = {}
        back = {}
        for z in reversed(order):
            costs[z] = {}
            for move in ranges[z]:
                detour, displacement = 0, abs(move)
                for child, offsets in adjacent[z].items():
                    if child == parent[z]:
                        continue
                    options = []
                    for other, (length, distance) in costs[child].items():
                        gaps = [abs(delta + move - other) for delta in offsets]
                        extra = sum(g + 20 for g in gaps if g)
                        options.append((length + extra, distance, other))
                    best, dist, choice = min(options)
                    detour += best
                    displacement += dist
                    back[child, move] = choice
                costs[z][move] = detour, displacement
        result[root] = min(costs[root], key=costs[root].get)
        for z in order[1:]:
            result[z] = back[z, result[parent[z]]]
    return result


def alignment(agent, choices, rects):
    """Spend only spare height. Choose shared levels for adjacent stage taps first."""
    shifts = {}

    def anchor(z, link, side):
        local = choices[z]
        _x, y, _X, Y = rects[z]
        _a, b, _c, d = local["rect"]
        tip = terminal(local["plan"], link, side)[0][1]
        mid = tick((y + Y - b - d - 20) / 2)
        spare = max(0, (Y - y - local["h"]) // 10 * 5)
        return tip + mid, spare

    for link in agent["links"]:
        if not link["power"] or link["returnBus"]:
            continue
        z, k = link["zones"]
        l, dl = anchor(z, link, 0)
        r, dr = anchor(k, link, 1)
        shifts.setdefault(z, max(-dl, min(dl, r + shifts.get(k, 0) - l)))
        shifts.setdefault(k, max(-dr, min(dr, l + shifts[z] - r)))
    # Relax signal pairs within each frame's remaining vertical clearance.
    # One move is shared by every pin of the symbol.
    signals = [link for link in agent["links"] if not link["power"]]
    if agent.get("compact"):
        headings = {group[0] for group in agent["sections"].values()}
        ranges = {}
        levels = []
        for link in signals:
            z, k = link["zones"]
            levels.append((z, k, anchor(z, link, 0)[0] - anchor(k, link, 1)[0]))
            for side, key in enumerate((z, k)):
                if key in shifts:
                    ranges[key] = [shifts[key]]
                    continue
                limit = anchor(key, link, side)[1]
                lo, hi = -limit, limit
                if key not in headings:
                    b, d = choices[key]["rect"][1::2]
                    y, Y = rects[key][1::2]
                    mid = tick((y + Y - b - d - 20) / 2)
                    lo, hi = y - b + 10 - mid, Y - d - 10 - mid
                ranges[key] = range(lo, hi + 1, 5)
        aligned = align_signals(levels, ranges)
        if aligned is not None:
            return shifts | aligned
    for _ in range(3):
        for z in choices:
            if any(z in link["zones"] and link["power"] for link in agent["links"]):
                continue
            goals = []
            for link in signals:
                if z not in link["zones"]:
                    continue
                i = link["zones"].index(z)
                k = link["zones"][1 - i]
                y, limit = anchor(z, link, i)
                target, _ = anchor(k, link, 1 - i)
                goals.append(target + shifts.get(k, 0) - y)
            if goals:
                shifts[z] = max(-limit, min(limit, tick(sum(goals) / len(goals))))
    return shifts


def routes(p, link, a, b):
    z, k = link["zones"]
    left, right = (p["frames"][i]["rect"] for i in (z, k))
    if left[2] >= right[0] or a[0] >= b[0]:
        return
    # Each bend stays in one of the two owning zones. Exactly one
    # horizontal segment spans their common gutter.
    fixed = obstacles(p) + [v["rect"] for v in p.get("notes", [])]
    for frame in p["frames"].values():
        x, _y, X, Y = frame["rect"]
        fixed.append([x, Y - 20, X, Y])
    lines = edges(p)

    def clear(u, v):
        bb = bounds(u, v)
        if any(intersects(bb, area, 1) for area in fixed):
            return False
        for c, d, n, _ in lines:
            if (
                u[0] == v[0]
                and c[0] == d[0]
                and 0 < abs(u[0] - c[0]) < 10
                and max(min(c[1], d[1]), bb[1]) < min(max(c[1], d[1]), bb[3])
            ):
                return False
            if not intersects(bb, bounds(c, d)):
                continue
            if n != link["net"] or not any(on(q, c, d) and on(q, u, v) for q in (a, b)):
                return False
        return not any(on(q[:2], u, v) for q in p["pins"].values())

    if a[1] == b[1]:
        paths = [[a, b]]
    else:
        mid = tick((left[2] + right[0]) / 2)
        lanes = sorted(range(a[0] + 5, b[0], 5), key=lambda x: abs(x - mid))
        paths = [[a, (x, a[1]), (x, b[1]), b] for x in lanes]
    for path in paths:
        wires = []
        for u, v in pairwise(path):
            bb = bounds(u, v)
            if contains(left, bb):
                owner = z
            elif contains(right, bb):
                owner = k
            elif contains(left, bounds(u, u)) and contains(right, bounds(v, v)):
                owner = z
                if any(intersects(bb, f["rect"]) for i, f in p["frames"].items() if i not in (z, k)):
                    break
            else:
                break
            if not clear(u, v):
                break
            wires.append(
                {"zone": owner, "net": link["net"], "points": [u, v], "label": False, "interzone": True}
            )
        else:
            yield wires


def connect(agent, p):
    for f in p["frames"].values():
        f["outline"] = False
    # Match neighboring pairs in a common corridor. Backtrack when the
    # first elbow prevents the other signal from leaving its stub.
    bundles = {}
    for link in agent["links"]:
        bundles.setdefault(tuple(link["zones"]), []).append(link)
    for bundle in bundles.values():
        jobs = []
        for link in bundle:
            a, start, first = terminal(p, link, 0)
            b, stub, mark = terminal(p, link, 1)
            if link["returnBus"]:
                if a[1] != b[1]:
                    raise ValueError(("unaligned return buses", link["pins"]))
                if first and any(
                    other["returnBus"]
                    and other["net"] == link["net"]
                    and other["zones"][0] == link["zones"][1]
                    for other in agent["links"]
                ):
                    stub, mark = start, first
                if not mark:
                    raise ValueError(("missing ground lead", link["pins"]))
            if mark:
                p["marks"].remove(mark)
                p["wires"].remove(stub)
            else:
                stub.pop("receiver", None)
                stub["label"] = False
            jobs.append((link, a, b))
        if not route_bundle(p, jobs, [256]):
            raise ValueError(("no clear adjacent path", [l["pins"] for l in bundle]))
    return [{**link, "decision": "joined"} for link in agent["links"]]


def route_bundle(p, jobs, budget):
    if not jobs:
        return True
    for wires in routes(p, *jobs[0]):
        if budget[0] <= 0:
            break
        budget[0] -= 1
        p["wires"].extend(wires)
        if route_bundle(p, jobs[1:], budget):
            return True
        del p["wires"][-len(wires) :]
    return False
