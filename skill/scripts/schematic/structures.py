"""Composable stage solvers. All lengths are local clearances relative to measured terminals."""

from collections import defaultdict

from orthogonal import tick, up


def validate(spec, intent):
    """Coordinates are never intent. Check semantic fields before the search."""
    zones = intent["zones"]
    forbidden = {
        "x",
        "y",
        "xy",
        "rect",
        "dx",
        "dy",
        "points",
        "at",
        "position",
        "rotation",
        "origin",
        "vertices",
        "coordinates",
        "bbox",
    }

    def check(v):
        if isinstance(v, dict):
            if set(map(str.lower, v)) & forbidden:
                raise ValueError("geometric hint in intent")
            for t in v.values():
                check(t)
        elif isinstance(v, list):
            for t in v:
                check(t)
        elif not isinstance(v, str):
            raise TypeError("intent accepts role names only")

    check(intent)
    if "instances" in intent:
        from identity import index_symbols

        index_symbols(spec["connectivity"], intent["instances"])
    it = spec["intent"]
    for group in intent.get("paths", []) + intent.get("symmetryGroups", []):
        row = group["zones"] if isinstance(group, dict) else group
        if len(row) < 2 or not set(row) <= zones.keys():
            raise ValueError("unknown stage path")
        if isinstance(group, dict):
            if (
                group not in intent.get("symmetryGroups", [])
                or set(group) != {"zones", "mode", "pairs"}
                or len(row) != 2
                or group["mode"] not in ("repeat", "mirror")
            ):
                raise ValueError("symmetry group")
            pairs = group["pairs"]
            if not pairs or any(len(pair) != 2 for pair in pairs):
                raise ValueError("empty or ambiguous pairing")
            for z, col in zip(row, zip(*pairs)):
                if len(set(col)) != len(col) or not set(col) <= it["roles"][z].keys():
                    raise ValueError("channel role")
    for pair in intent.get("railDomains", []):
        if (
            set(pair) != {"supply", "returnNet"}
            or len(set(pair.values())) != 2
            or not set(pair.values()) <= set(it["rails"])
        ):
            raise ValueError("supply domain")
    if set(intent.get("interfaces", [])) - set(it["signals"] + it["rails"]):
        raise ValueError("unknown interface")
    for z, policy in zones.items():
        roles = it["roles"][z]
        if "direction" in policy and (
            policy["direction"] not in ("forward", "reverse")
            or not policy.get("stages")
            or any(t["kind"] != "signal" for t in policy["stages"])
        ):
            raise ValueError("direction requires a signal cascade")
        for domain in policy.get("railDomains", []):
            if domain not in intent.get("railDomains", []):
                raise ValueError("undeclared rail domain")
        for stage in policy.get("stages", []):
            if set(stage) - {
                "kind",
                "members",
                "core",
                "reference",
                "inputs",
                "coupled",
                "supply",
                "returnNet",
                "branches",
                "output",
                "control",
                "legs",
                "returns",
                "outer",
                "via",
                "start",
            }:
                raise ValueError("stage fields")
            if stage.get("core") and stage["core"] not in policy["core"]:
                raise ValueError("stage owner")
            if not set(stage.get("members", [])) <= roles.keys():
                raise ValueError("unknown stage role")
        for loop in policy.get("loops", []):
            if "via" in loop:
                if (
                    set(loop) != {"output", "sense", "via"}
                    or not loop["via"]
                    or not set(loop["via"]) <= roles.keys()
                    or any(s["kind"] != "signal" for s in policy["stages"])
                ):
                    raise ValueError("cross-stage feedback")
                continue
            if (
                set(loop) != {"sense", "output", "reference", "parallel"}
                or not set(loop["parallel"]) <= roles.keys()
            ):
                raise ValueError("invalid feedback")
        for row in policy.get("paths", []):
            if not all((p in roles or p.rsplit(".", 1)[0] in roles) for p in row):
                raise ValueError("unknown terminal")


def lead(d, r, n):
    return d.terminal(r, n)


def choose(d, a, b, exclude=()):
    matches = [r for r in d.roles if r not in exclude and len(d.pinmap[r]) == 2 and d.networks(r) == {a, b}]
    if len(matches) != 1:
        raise ValueError(("ambiguous branch", a, b, matches))
    return matches[0]


def rail_tree(d, roles, high, low, x, y, step):
    h = up(max(map(d.span, roles)) / 2) + 10
    d.parallel_bank(roles, high, low, x, y, step, y + h, y - h)
    return y + h, y - h


def shared_pulls(d, stage):
    rs = stage["members"]
    (supply,) = set.intersection(*(d.networks(r) for r in rs))
    pitch = max(d.pitch + 10, up(max(len(d.other(r, supply)) for r in rs) * 6 + 15))
    low = supply in d.spec["intent"].get("returns", [d.common])
    y = (up(max(map(d.span, rs)) / 2) + 15) * (-1 if low else 1)
    for j, r in enumerate(rs):
        d.bias(r, supply, j * pitch, 0, 270 if low else 90)
        d.port(lead(d, r, d.other(r, supply)), 90 if low else 270, length=45)
    d.shared_rail([lead(d, r, supply) for r in rs], "x", y)
    d.flag(supply, (tick((len(rs) - 1) * pitch / 2), y))


def pair(d, r, n, a, b):
    """Fit a two-terminal branch in a measured horizontal/vertical corridor."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    if (dx and dy) or abs(dx) + abs(dy) < d.span(r) + 5:
        raise ValueError(("branch span", r, a, b))
    angle = (180 if dx > 0 else 0) if dx else (270 if dy > 0 else 90)
    d.bias(r, n, tick((a[0] + b[0]) / 2), tick((a[1] + b[1]) / 2), angle)
    d.path(a, lead(d, r, n))
    d.path(lead(d, r, d.other(r, n)), b)


def rail_cap(d, owner, level, wall, inner):
    (r,) = [r for r, p in d.policy["owners"].items() if p == owner]
    _x, y = d.pos(owner)
    n = d.net(owner)
    d.path(owner, (wall, y), (wall, level))
    pair(d, r, n, (wall, level), (inner, level))
    direction = 90 if level > y else 270
    d.flag(n, (wall, level), direction, 10)
    d.flag(d.common, (inner, level), direction, 10)
    d.island(d.common, "Separate bypass returns on opposite supply pins")


def feedback_envelope(d, loop, wall, outer, levels):
    a, b = loop["output"], loop["sense"]
    na, nb = d.net(a), d.net(b)
    _x, y = d.pos(a)
    _u, v = d.pos(b)
    d.path(a, (wall, y))
    d.path(b, (outer, v))
    for yy, r in zip(levels, loop["parallel"], strict=True):
        pair(d, r, na, (wall, yy), (outer, yy))
    for n, k, h in [(na, wall, y), (nb, outer, v)]:
        d.path((k, h), (k, levels[0]), net=n, label=True)
        d.path((k, levels[0]), (k, levels[-1]), net=n)
    d.require(a, *[lead(d, r, na) for r in loop["parallel"]])
    d.require(b, *[lead(d, r, nb) for r in loop["parallel"]])


def analog_network(d, loop, s, wall, outer, level, bottom):
    """Summing arm, bridged inputs and shunt arm identified by adjacency."""
    a, b, h = [loop[k] for k in ("output", "sense", "reference")]
    na, nb, nh = map(d.net, (a, b, h))
    (cap,) = loop["parallel"]

    def adjacent(n):
        return {d.other(r, n): r for r in d.roles if n in d.networks(r) and len(d.pinmap[r]) == 2}

    fb = adjacent(na)
    inv = adjacent(nb)
    non = adjacent(nh)
    (upper,) = set(fb) & set(inv)
    (lower,) = set(non) - {d.common}
    bridge = choose(d, upper, lower)
    bx = d.pos(b)[1]
    hx = d.pos(h)[1]
    ay = d.pos(a)[1]
    mid = 2 * outer - wall
    trunk = mid + s * 55
    d.path(a, (wall, ay))
    d.path((wall, ay), (wall, level), net=na, label=True)
    d.path(b, (outer, bx), (outer, level))
    d.path(h, (outer, hx), (outer, bottom))
    top = level + 40
    pair(d, cap, na, (wall, level), (outer, level))
    d.path((wall, level), (wall, top), net=na)
    pair(d, fb[upper], na, (wall, top), (mid, top))
    d.path((mid, top), (mid, level), net=upper)
    pair(d, inv[upper], nb, (outer, level), (mid, level))
    pair(d, non[lower], nh, (outer, bottom), (mid, bottom))
    pair(d, bridge, upper, (mid, level), (mid, bottom))
    for n, y in [(upper, level), (lower, bottom)]:
        (inlet,) = set(adjacent(n)) - {na, nb, nh, upper, lower, d.common}
        r = adjacent(n)[inlet]
        pair(d, r, n, (mid, y), (trunk, y))
        d.port((trunk, y), 0 if s > 0 else 180, inlet, 30)
    base = bottom - 65
    pair(d, non[d.common], nh, (outer, bottom), (outer, base))
    pair(d, adjacent(lower)[d.common], lower, (mid, bottom), (mid, base))
    d.path((outer, base), (mid, base), net=d.common)
    d.flag(d.common, (mid, base), 270, 10)
    d.island(d.common, "Local return under each differential input arm")


def amplifier(d, stage):
    c = stage["core"]
    d.put(c, 0, 0)
    loops = d.policy["loops"]
    for loop in loops:
        a, _b, h = [loop[k] for k in ("output", "sense", "reference")]
        angle = d.direction(a)
        s = 1 if angle == 0 else -1
        wall = d.pos(a)[0] + s * ((25 if s > 0 else 10) + 5 * (d.variation % 2))
        gap = max(55, up(max(d.span(r) for r in loop["parallel"]) + 15))
        outer = wall + s * gap
        (supply,) = [k for k in d.pinmap[c] if d.direction(k) == angle and d.net(k) in d.supplies]
        high = d.pos(supply)[1] > d.pos(a)[1]
        level = up(d.symbol(c)[0][3]) + 30 + 5 * (d.variation // 2)
        if d.net(h) == d.common:
            feedback_envelope(d, loop, wall, outer, [level + i * 40 for i in range(len(loop["parallel"]))])
            gx = outer - 15 * s
            d.path(h, (gx, d.pos(h)[1]))
            d.flag(d.common, (gx, d.pos(h)[1]), 270, 20)
            d.island(d.common, "Reference pin separated from decoupling by supply lead")
        else:
            analog_network(d, loop, s, wall, outer, level, -55)
        side = wall - s * 20 if high else wall
        rail_cap(d, supply, 55 if high else -65, side, side - s * 65)


def stage_layout(d):
    ops = {"pulls": shared_pulls, "amplifier": amplifier, "fanout": pin_fanout}
    stages = d.policy["stages"]
    if len(stages) == 1 and stages[0]["kind"] == "tapped":
        from tapped import tapped

        tapped(d, stages[0])
        stages = []
    if stages and all(t["kind"] == "inverting" for t in stages):
        from inverting import compose

        compose(d, stages)
        stages = []
    if len(stages) == 1 and stages[0]["kind"] == "coupled":
        from coupled import coupled

        coupled(d, stages[0])
        stages = []
    if stages and all(
        t["kind"] in {"series", "differential", "bias", "driver", "followers", "termination", "return"}
        for t in stages
    ):
        from discrete import compose

        compose(d, stages)
        stages = []
    if stages and all(t["kind"] == "bundle" for t in stages):
        from flow import signal_flow

        signal_flow(d, stages)
        stages = []
    if stages and all(t["kind"] == "signal" for t in stages):
        from cascade import align_groups, discover
        from flow import signal_flow

        paired = discover(d) if "direction" not in d.policy else None
        if paired:
            from close_net import complete

            align_groups(d, paired)
            complete(d)
        else:
            signal_flow(d, stages)
        stages = []
    for stage in stages:
        kind = stage["kind"]
        if kind not in ops:
            raise ValueError(("unsupported structure", kind))
        ops[kind](d, stage)
    # An entire feedback loop must remain physically traceable, including unnamed junctions.
    for n in sorted({d.net(p) for r in d.roles for p in d.pinmap[r]}):
        if not any(item[1] == n for item in d.exceptions):
            d.require(*(p for r in d.roles for p in d.terminals(r, n)))


def bundle_route(d, chain):
    """Fan out tightly pitched inputs to a common bank of series elements."""
    chain = sorted(chain, key=lambda row: -d.pos(row[0])[1])
    left = min(d.pos(p)[0] for p, r in chain)
    pitch = max(40, up(max(d.span(r) for p, r in chain) / 2 + 20))
    x = left - 85 - 5 * len(chain)
    low = d.pos(chain[-1][0])[1]
    for j, (p, r) in enumerate(chain):
        yp = d.pos(p)[1]
        y = low + (len(chain) - 1 - j) * pitch
        n = d.net(p)
        col = left - 80 - j * 5
        d.bias(r, n, x - 25, y, 0)
        d.path(p, (col, yp), (col, y), lead(d, r, n))
        d.port(lead(d, r, d.other(r, n)), 180)
    return x


def pin_fanout(d, stage):
    core = stage["core"]
    d.put(core, 0, 0, d.orient_core(core, [(k, 180) for k in stage["inputs"]]))
    bypin = defaultdict(list)
    for r, p in d.policy["owners"].items():
        bypin[p].append(r)
    inputs = stage["inputs"]
    left = bundle_route(d, [(p, r) for p, r in d.policy["paths"] if p in inputs])
    couple = stage["coupled"]
    sense = stage["reference"]
    east = d.pos(sense)[0]
    x0 = east + 55
    y0 = tick(sum(d.pos(p)[1] for p in couple) / len(couple))
    west = d.pos(inputs[0])[0]
    done = set(inputs + couple + [sense] + list(bypin))
    grounds = defaultdict(list)
    for p in d.pinmap[core]:
        if p in done:
            continue
        if d.net(p) == d.common:
            grounds[d.direction(p)].append(p)
        else:
            d.port(p)
    g = d.common
    d.island(g, "Returns separated by signal pins and supply banks")
    # Group digital reference pins on one trunk. Strap pins outside the cluster get their own exit.
    group = [p for p in grounds[180] if d.pos(p)[1] < d.pos(inputs[-1])[1]]
    tx = west - 45
    d.shared_rail(group, "y", tx)
    d.flag(g, (tx, min(d.pos(p)[1] for p in group)), 180, 15)
    for p in set(grounds[180]) - set(group):
        y = d.pos(p)[1]
        d.path(p, (west - 75, y))
        d.flag(g, (west - 75, y), 90, max(40, d.pos(inputs[-1])[1] + (len(inputs) - 1) * 40 - y))

    def bank(p, rs, x, y):
        n = d.net(p)
        high, low = rail_tree(d, rs, n, g, x, y, d.pitch + 5)
        xx, yy = d.pos(p)
        rail = high
        bend = x - 25 if xx > 0 else x - 35
        d.path(p, (bend, yy), (bend, rail), (x, rail))
        d.flag(n, (x, rail), 90, 10)
        return low, x + (len(rs) - 1) * (d.pitch + 5)

    for p, rs in bypin.items():
        x, y = d.pos(p)
        if x < 0:
            low, end = bank(p, rs, left + 25, -140)
            d.flag(g, (end, low), 270, 10)
        elif len(rs) > 1:
            sign = 1 if y > y0 else -1
            low, end = bank(p, rs, east + 65, sign * 145)
            q = min(grounds[0], key=lambda q: abs(d.pos(q)[1] - y))
            grounds[0].remove(q)
            turn = end + 30
            d.path(q, (turn, d.pos(q)[1]), (turn, low), (end, low))
            d.flag(g, (turn, low), 0, 10)
        else:
            supply = p
    # Adjacent same-net pins feed a coupling element, independent reference branch below.
    n = d.net(couple[0])
    a = d.net(supply)
    d.shared_rail(couple, "y", x0)
    rx = x0 + 60
    gx = rx + 55
    pair(d, choose(d, n, a), n, (x0, y0), (rx, y0))
    sy = d.pos(supply)[1]
    d.path(supply, (rx, sy), (rx, y0))
    pair(d, bypin[supply][0], a, (rx, y0), (gx, y0))
    d.flag(a, (rx, sy), 90, 35)
    line = y0 - 45
    d.path(sense, (x0, d.pos(sense)[1]), (x0, line))
    pair(d, choose(d, d.net(sense), g), d.net(sense), (x0, line), (rx, line))
    d.path((rx, line), (gx, line), (gx, y0), net=g)
    for p in grounds[0]:
        yy = d.pos(p)[1]
        d.path(p, (gx, yy), (gx, y0))
    d.flag(g, (gx, line), 270, 10)
