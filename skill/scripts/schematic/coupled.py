"""Compose dual winding interfaces from pin sides and graph neighbourhoods."""

from collections import defaultdict

from close_net import complete
from discrete import one
from layout import rotate
from orthogonal import tick


def ordered(d, r, west, east):
    for flip in [False, True]:
        for a in range(0, 360, 90):

            def vector(n):
                x, y, t = d.mapped(d.terminal(r, n), 0)
                return (*rotate(-x if flip else x, y, a), ((180 - t if flip else t) + a) % 360)

            if all(vector(n)[2] == 180 for n in west) and all(vector(n)[2] == 0 for n in east):
                if all(vector(n)[1] > vector(t)[1] for n, t in zip(west, west[1:])):
                    return a, flip, sorted(east, key=lambda n: -vector(n)[1])
    raise ValueError(("incompatible pin order", r))


def bank(d, roles, a, b, x, y, sgn, pitch):
    for i, r in enumerate(roles):
        d.bias(r, a, x + i * pitch, y, 90 if sgn == 1 else 270)
    for net, level in [(a, y + sgn * 35), (b, y - sgn * 35)]:
        d.shared_rail([d.terminal(r, net) for r in roles], "x", level)


def coupled(d, stage):
    c = stage["core"]
    g = stage["returnNet"]
    rail = stage["supply"]
    filters = stage["coupled"]
    pitch = 50 + 5 * (d.variation % 2)
    src = d.networks(c)
    rows = []

    def node_y(n):
        return tick(sum(d.pos(t)[1] for t in d.terminals(c, n)) / len(d.terminals(c, n)))

    inputs = set.union(*(d.networks(r) & src for r in filters))
    a = d.orient_core(c, [(p, 0) for n in inputs for p in d.terminals(c, n)])
    d.put(c, 0, 0, a)
    for r in filters:
        west = sorted(src & d.networks(r), key=lambda n: -node_y(n))
        rot, flip, east = ordered(d, r, west, d.networks(r) - src)
        rows.append((sum(node_y(n) for n in west), r, rot, flip, west, east))
    rows.sort(reverse=True)
    groups = defaultdict(list)
    for r in d.roles:
        if r != c and r not in filters:
            groups[frozenset(d.networks(r))].append(r)

    def fetch(*ns):
        return groups.get(frozenset(ns), [])

    def pair(n, m):
        return one(fetch(n, m), ("branch", n, m))

    right = max(d.pos(p)[0] for p in d.pinmap[c])
    left = min(d.pos(p)[0] for p in d.pinmap[c])
    fx = right + 5 * pitch
    for i, (_, r, rot, flip, west, east) in enumerate(rows):
        y = (len(rows) - 1 - 2 * i) * 115
        d.put(r, fx, y, rot, flip)
        for j, (n, o) in enumerate(zip(west, east)):
            sign = 1 - 2 * j
            crest = y + sign * 50
            # Each bootstrap belongs to a distinct output, even with duplicated switch pins.
            boots = one([k for k in src - {rail, g, n} if fetch(k, n)], "bootstrap")
            z = pair(n, boots)
            x = right + (2 + j) * pitch + 10
            d.bias(z, boots, x, crest, 180)
            shunts = fetch(o, g)
            line = y + sign * 100
            x = fx + pitch + 10
            bank(d, shunts, o, g, x, y + sign * 65, sign, pitch)
            branch = one(
                [
                    k
                    for k in groups
                    if o in k and g not in k and len(k) == 2 and not set(k).intersection(set(east) - {o})
                ],
                "damping",
            )
            mid = one(set(branch) - {o}, "series node")
            end = x + pitch * len(shunts)
            d.bias(pair(o, mid), o, end, y + sign * 75, 90 if sign == 1 else 270)
            d.bias(pair(g, mid), g, end, y + sign * 30, 270 if sign == 1 else 90)
            d.path(
                d.terminal(r, o), (fx + 35, d.pos(d.terminal(r, o))[1]), (fx + 35, line), (end + 35, line)
            )
            d.path((end, line), d.terminal(pair(o, mid), o))
            d.path((x, y + sign * 30), (x, y), net=g)
            d.path(d.terminal(pair(g, mid), g), (end, y), (x, y))
        plug = pair(*east)
        a, flip, _ = ordered(d, plug, east, [])
        d.put(plug, end + 65, y, a, flip)
        for j, n in enumerate(east):
            t = d.terminal(plug, n)
            d.path(t, (end + 35, d.pos(t)[1]), (end + 35, y + (1 - 2 * j) * 100))
        d.flag(g, (x, y), 180, 10)
    # Group repeated rail pins first, then feed the corresponding capacitor arrays.
    rc = [p for p in d.pinmap[c] if d.direction(p) == 0]
    for n, offset in [(g, 15), (rail, 35)]:
        group = [p for p in rc if d.net(p) == n]
        d.shared_rail(group, "y", right + offset)
    for n in sorted(inputs):
        pins = d.terminals(c, n)
        if len(pins) > 1:
            d.shared_rail(pins, "y", right + 55)
    caps = fetch(rail, g)
    for s, rs in [(1, caps[: len(caps) // 2]), (-1, caps[len(caps) // 2 :])]:
        if not rs:
            continue
        x = right + pitch
        y = s * 220
        bank(d, rs, rail, g, x, y, s, pitch)
        d.flag(g, (x, y - s * 35), 180, 20)
        d.path((x, y + s * 35), (right + 35, y + s * 35), (right + 35, 0), net=rail)
    d.flag(rail, (right + 35, 0), 0, 10)
    # The existing rail trunk is already continuous.
    d.flag(g, (right + 15, max(d.pos(t)[1] for t in rc if d.net(t) == g)), 90, 55)

    def controls():
        supply = one(set(d.supplies) - {rail}, "bias rail")
        ctrl = [p for p in d.pinmap[c] if d.direction(p) == 180]
        ground = [p for p in ctrl if d.net(p) == g]
        d.shared_rail(ground, "y", left - 15)
        d.flag(g, (left - 15, 0), 180, 10)
        pins = sorted([p for p in ctrl if d.net(p) != g], key=lambda p: -d.pos(p)[1])
        pulls = []
        shunts = []
        for j, t in enumerate(pins):
            n = d.net(t)
            y = tick(((len(pins) - 1) / 2 - j) * (25 + 5 * (d.variation // 2)))
            if n in d.spec["intent"]["signals"]:
                pt = (left - 105, y)
                d.port(pt, 180, n, length=70)
                continue
            ks = fetch(n, g)
            if not ks:
                raise ValueError(("unmapped bias", n))
            for u, k in enumerate(ks):
                x = left - 160
                d.bias(k, n, x, y + (len(ks) - 1 - 2 * u) * 10, 0)
                shunts.append(d.terminal(k, g))
            if fetch(n, supply):
                pulls.append((n, pair(n, supply), y))
            for sig in d.spec["intent"]["signals"]:
                if fetch(sig, n):
                    q = pair(sig, n)
                    d.bias(q, n, left - 255, y, 0)
                    # Keep a lateral rail crossing on a plain segment, turn before the caption.
                    pin = d.terminal(q, sig)
                    turn = (d.pos(pin)[0] - 55, d.pos(pin)[1])
                    d.path(pin, turn)
                    d.port(turn, 270, sig, length=35)
        d.shared_rail(shunts, "y", left - 200)
        d.flag(g, (left - 200, 0), 180, 15)
        for n, k, y in pulls:
            d.bias(k, n, left - 255, y + 10, 0)
        tap = left - 295
        d.shared_rail([d.terminal(k, supply) for n, k, y in pulls], "y", tap)
        d.flag(supply, (tap, 0), 180, 15)

    controls()
    d.island(g, "Source, bias, output filter and local decoupling returns")
    complete(d)
