"""General cascade fallback. Stage membership and order are functional, with no pin coordinates."""

from collections import defaultdict

from geometry import flag_area, flag_caption
from orthogonal import connect_tree, extent, tick, up


def signal_flow(d, stages):
    """Orient signal terminals to face neighbouring stages. Size columns before packing."""
    expanded = all(s["kind"] == "bundle" for s in stages)
    arcs = [loop for loop in d.policy.get("loops", []) if "via" in loop]
    returns = [r for arc in arcs for r in arc["via"]]
    if len(set(returns)) != len(returns):
        raise ValueError("feedback element reused")
    stages = [dict(stage, members=[r for r in stage["members"] if r not in returns]) for stage in stages]
    stages = [s for s in stages if s["members"]]
    if d.policy.get("direction") == "reverse":
        stages.reverse()
    owners = {}
    for i, stage in enumerate(stages):
        for r in stage["members"]:
            if r in owners:
                raise ValueError(("stage conflict", r))
            owners[r] = i
    if set(owners) | set(returns) != set(d.roles):
        raise ValueError(("stage coverage", set(d.roles) ^ set(owners)))
    nets = defaultdict(list)
    for r in owners:
        for p in d.pinmap[r]:
            nets[d.net(p)].append(p)

    def orientation(r):
        preferred = []
        for p in d.pinmap[r]:
            n = d.net(p)
            if n in d.spec["intent"]["rails"]:
                continue
            for q in nets[n]:
                u = q.rsplit(".", 1)[0]
                if owners[u] != owners[r]:
                    preferred.append((p, 0 if owners[u] > owners[r] else 180))
        return d.orient_core(r, preferred)

    x = 0
    for stage in stages:
        rs = stage["members"]
        if expanded and d.variation % 2:
            rs = list(reversed(rs))
        if expanded and d.parts and all(len(d.pinmap[r]) == 2 for r in rs):

            def source_y(r):
                return -sum(
                    d.pos(q)[1]
                    for n in d.networks(r)
                    if n not in d.spec["intent"]["rails"]
                    for q in nets[n]
                    if d.key(q) in d.pins
                )

            rs = sorted(rs, key=source_y, reverse=bool(d.variation % 2))
        angles = [orientation(r) for r in rs]
        spans = []
        for r, a in zip(rs, angles):
            box, pins = d.symbol(r, a)
            spans.append(extent([box] + [(u, v, u, v) for u, v, _ in pins.values()]))
        x += up(-min(t[0] for t in spans))
        reserve = max(
            (len(d.net(p)) for r in rs for p in d.pinmap[r] if not d.net(p).startswith("$")), default=0
        )
        gap = up(95 + reserve * 6) if expanded else d.pad * 2 + 25
        row_gap = gap
        if expanded and len(rs) > 5 and all(len(d.pinmap[r]) == 2 for r in rs):
            row_gap = 50 + 10 * (d.variation // 2)
        compact = expanded and d.variation >= 4
        if compact:
            row_gap = 40 + 10 * ((d.variation - 4) // 2)
        heights = [up(t[3] - t[1]) + row_gap for t in spans]
        y = tick(sum(heights) / 2)
        for r, a, h in zip(rs, angles, heights):
            d.put(r, x, y - tick(h / 2), a)
            y -= h
        separation = (gap + 55 if expanded else 60) + 10 * (d.variation // 2)
        if compact:
            separation = up(30 + 25 * ((d.variation - 4) // 2) + reserve * 4)
        x += up(max(t[2] for t in spans)) + separation
    if arcs:
        return_paths(d, arcs)
        for r in returns:
            for p in d.pinmap[r]:
                nets[d.net(p)].append(p)
    if expanded:
        return expanded_exit(d, nets)
    route_network(d, nets, seeded=bool(arcs))


def return_paths(d, arcs):
    """Route short loops next to their owner. Reserve outside lanes for overlapping longer spans."""
    from structures import pair

    base = extent(v["bbox"] for v in d.parts.values())
    spans = []
    for loop in arcs:
        a, b = loop["output"], loop["sense"]
        x, y = d.pos(a)
        u, v = d.pos(b)
        lengths = [up(max(d.span(r) + d.pad * 2, 60)) for r in loop["via"]]
        if not lengths or any(len(d.pinmap[r]) != 2 for r in loop["via"]):
            raise ValueError(("feedback needs series two-terminal elements", loop))
        length = max(abs(x - u), sum(lengths))
        left = tick((x + u - length) / 2)
        spans.append((length, left, x >= u, y + v, lengths, loop))
    lanes = {1: [], -1: []}
    for width, left, reverse, bias, lengths, loop in sorted(spans, key=lambda s: s[0]):
        sign = (1 if bias >= 0 else -1) * (-1 if d.variation % 2 else 1)
        right = left + width
        track = lanes[sign]
        level = next(
            (i for i, row in enumerate(track) if all(q + 30 < left or right + 30 < p for p, q in row)),
            len(track),
        )
        if level == len(track):
            track.append([])
        track[level].append((left, right))
        y = (up(base[3]) if sign > 0 else -up(-base[1])) + sign * (50 + level * 45)
        x = right if reverse else left
        n = d.net(loop["output"])
        pitch = (width - sum(lengths)) / len(lengths)
        for k, (r, span) in enumerate(zip(loop["via"], lengths)):
            end = tick(x + (-1 if reverse else 1) * (span + pitch))
            if k == len(lengths) - 1:
                end = left if reverse else right
            if n not in d.networks(r):
                raise ValueError(("feedback order", r, n))
            pair(d, r, n, (x, y), (end, y))
            x = end
            n = d.other(r, n)
        if n != d.net(loop["sense"]):
            raise ValueError(("wrong feedback sense", loop))


def route_network(d, nets, seeded=False):
    """Reserve interfaces, then close sparse local nets before high fan-out trunks."""
    named = set(d.spec["intent"]["signals"] + d.spec["intent"]["rails"])
    for n in sorted(named & nets.keys()):
        points = nets[n]

        def rank(p):
            x, y = d.pos(p)
            a = d.direction(p)
            return [-x, -y, x, y][a // 90]

        p = min(points, key=rank)
        angle = d.direction(p)
        if n in d.spec["intent"]["rails"]:
            d.flag(n, p, angle, 15)
            d.reserved.extend([flag_caption(d.marks[-1]), flag_area(d.marks[-1])])
        elif seeded:
            from orthogonal import escape

            tip = escape(d.pos(p), angle)
            d.path(*tip, net=n)
            d.port(tip[-1], angle, n)
        else:
            d.port(p, angle)
    if seeded:
        from close_net import complete

        complete(d)
        return
    for n in sorted(nets, key=lambda n: (len(nets[n]), n)):
        if len(nets[n]) == 1:
            if n not in named:
                raise ValueError(("dangling anonymous pin", n))
            continue
        connect_tree(d, n, nets[n], cross=8 + d.variation * 4)


def expanded_exit(d, nets):
    """Escape a dense pin row before adding symbols. Use one clear lane per interface."""
    from close_net import complete
    from layout import bounds, intersects
    from orthogonal import escape, move

    named = set(d.spec["intent"]["rails"] + d.spec["intent"]["signals"])
    busy = [v["bbox"] for v in d.parts.values()]
    from enclosure import lanes

    access = lanes(d)
    tips = {}
    for pin, p in d.pins.items():
        net = d.nets.get(pin)
        if not net:
            continue
        seg = [tuple(p[:2]), access[pin][1]] if pin in access else escape(p[:2], p[2])
        d.path(*seg, net=net)
        tips[pin] = seg[-1]
        busy.extend(bounds(a, b) for a, b in zip(seg, seg[1:]))
    for n in sorted(nets, key=lambda k: (len(nets[k]), -len(k), k)):
        if n not in named:
            continue
        ps = nets[n]

        def rank(k):
            p = d.pos(k)
            a = d.direction(k)
            return (a % 180, len(d.pinmap[k.rsplit(".", 1)[0]]), [-p[0], -p[1], p[0], p[1]][a // 90])

        # A label belongs outside the through tree. Keep the stem available for joining.
        for k in sorted(ps, key=rank):
            a = access[d.key(k)][0] if d.key(k) in access else d.direction(k)
            p = tips[d.key(k)]
            adj = [q for q in d.pins.values() if q[2] == a and abs(q[0] - p[0]) + abs(q[1] - p[1]) <= 30]
            rail = n in d.spec["intent"]["rails"] and len(adj) <= 1
            length = 35 if rail else max(45, up(10 * len(n) + 15))
            end = move(p, a, length + 20)
            if any(intersects(bounds(move(p, a, 5), end), t) for t in busy):
                continue
            if rail:
                d.flag(n, p, a, 15)
                d.reserved.extend([flag_caption(d.marks[-1]), flag_area(d.marks[-1])])
            else:
                d.port(p, a, n, length)
            busy.append(bounds(p, end))
            break
        else:
            raise ValueError(("no boundary lane", n))
    complete(d)
