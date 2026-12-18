"""Tandem controls. Resolve each wiper chain by terminal incidence; no pin numbers or reference keys."""

from enclosure import lanes
from orthogonal import up
from structures import pair


def tapped(d, stage):
    c = stage["core"]
    hi = stage["supply"]
    lo = stage["returnNet"]
    inputs = d.terminals(c, hi)
    lower = d.terminals(c, lo)
    angle = d.orient_core(c, [(p, 90) for p in inputs] + [(p, 270) for p in lower])
    d.put(c, 0, 0, angle)
    rays = lanes(d)

    def one(seq):
        (v,) = seq
        return v

    active = set(d.pinmap[c]) - set(inputs + lower)
    taps = []
    switch = []
    for p in active:
        n = d.net(p)
        r = one([k for k in d.roles if k != c and n in d.networks(k)])
        after = d.other(r, n)
        if after == hi:
            switch.append((p, r))
        else:
            shunt = one([k for k in d.roles if k != c and d.networks(k) == {after, lo}])
            taps.append((p, r, shunt))
    if len(taps) != 2 or len(switch) > 1 or not all(d.direction(p) == 90 for p in inputs):
        raise ValueError("unsupported control geometry")
    taps.sort(key=lambda item: d.pos(item[0])[0])
    body = d.parts[d.roles[c]]["bbox"]
    pad = 5 * (d.variation // 2)
    side = max(60, up(max(-body[0], body[2])) + 10)
    lane = up(body[3] + 10) + pad
    top = lane + 40
    depth = max(95, up(-body[1]) + 50, up(max(d.span(v) for p, r, v in taps)) + 30) + pad
    if switch:
        sw, pull = switch[0]
        ground = one([q for q in lower if d.direction(q) == 90])
        lower.remove(ground)
        xg = d.pos(ground)[0]
        wall = side + 5
        d.path(ground, (xg, lane + 15), (wall, lane + 15), (wall, -depth))
        lower.append((wall, -depth))
        x = side + 35
        y = -lane - 10
        d.path(sw, (d.pos(sw)[0], y), (x, y))
        pair(d, pull, hi, (x, top), (x, y))
        d.port((x, y), 0, d.net(sw))
        inputs.append((x, top))
    d.shared_rail(inputs, "x", top)
    d.flag(hi, (d.pos(inputs[0])[0], top))
    for sign, (p, r, cap) in zip((-1, 1), taps):
        a, end = rays[d.key(p)]
        x = sign * (side + (65 if switch and sign == 1 else 20))
        if a % 180 == 0:
            d.path(p, (x, d.pos(p)[1]), (x, 0))
        else:
            v = lane if a == 90 else -lane
            d.path(p, (d.pos(p)[0], v), (x, v), (x, 0))
        dst = x + sign * (up(d.span(r)) + 30 + pad)
        n = d.net(p)
        pair(d, r, n, (x, 0), (dst, 0))
        node = d.other(r, n)
        pair(d, cap, node, (dst, 0), (dst, -depth))
        d.port((dst, 0), 180 if sign < 0 else 0, node)
        lower.append((dst, -depth))
    d.shared_rail(lower, "x", -depth, net=lo)
    d.flag(lo, (d.pos(lower[0])[0], -depth))
