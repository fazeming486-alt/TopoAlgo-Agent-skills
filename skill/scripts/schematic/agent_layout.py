"""Local composition from physical pin roles and declared reading decisions.

Each primitive consumes the complete local role set. Unsupported pin patterns fail
the candidate. The normal independent conductor and text checks run afterwards.
"""

from collections import Counter, defaultdict

from orthogonal import tick, up


def single(items, why):
    values = list(items)
    if len(values) != 1:
        raise ValueError((why, values))
    return values[0]


def ground(d, r):
    return single(d.networks(r) & set(d.spec["intent"]["returns"]), "return domain")


def horizontal(d, pin):
    a = d.direction(pin)
    if a not in (0, 180):
        raise ValueError(("requires lateral exit", pin))
    return 1 if a == 0 else -1


def compact_page(d):
    return d.spec["intent"]["agentLayout"].get("compact", False)


def fan_offsets(heights):
    """Expand dense runs on the drawing grid, keeping a gap to the next pin group."""
    offsets = [0] * len(heights)
    start = 0
    while start < len(heights):
        end = start
        while end + 1 < len(heights) and heights[end] - heights[end + 1] <= 15:
            end += 1
        room = heights[start] - heights[end]
        extra = 15 * (end - start) - room
        above = heights[start - 1] + offsets[start - 1] - heights[start] - 15 if start else extra
        below = heights[end] - heights[end + 1] - 15 if end + 1 < len(heights) else extra
        if end - start >= 2 and 0 < extra <= above + below:
            lift = max(extra - below, min(tick(extra / 2), above))
            for i in range(start, end + 1):
                offsets[i] = lift - (i - start) * 15 + heights[start] - heights[i]
        start = end + 1
    return offsets


def fan(d, row):
    # Keep adjacent same-domain pins on short combs. Never route around the body
    # to connect remote supply pins or cross unrelated rows with a common trunk.
    sides = defaultdict(list)
    for p in d.pinmap[d.core]:
        sides[horizontal(d, p)].append(p)
    rails = set(d.spec["intent"]["rails"])
    for sign, pins in sides.items():
        length = up(10 * max(len(d.net(p)) for p in pins) + 20)
        runs = []
        for p in sorted(pins, key=lambda k: -d.pos(k)[1]):
            prev = runs[-1][-1] if runs else None
            if (
                prev
                and d.net(p) in rails
                and d.net(prev) == d.net(p)
                and d.pos(prev)[1] - d.pos(p)[1] <= 15
                and d.pos(prev)[0] == d.pos(p)[0]
            ):
                runs[-1].append(p)
            else:
                runs.append([p])
        # Old authored sheets may request a fixed pitch explicitly. Compact
        # sheets keep plain pin stubs straight, regardless of name density.
        spread = row.get("spread") and not compact_page(d)
        shifts = fan_offsets([d.pos(g[0])[1] for g in runs]) if spread else [0] * len(runs)
        reach = max(map(abs, shifts))
        for i, (group, shift) in enumerate(zip(runs, shifts)):
            p = group[0]
            x, y = d.pos(p)
            if len(group) > 1:
                tap = x + sign * 15
                d.shared_rail(group, "y", tap)
                x = tap
            if shift:
                elbow = x + sign * (15 + reach - abs(shift))
                d.path((x, y), (elbow, y), (elbow, y + shift), net=d.net(p))
                x = elbow
            if shift or (
                reach
                and any(
                    shifts[j] and abs(d.pos(runs[j][0])[1] - y) <= 15
                    for j in (i - 1, i + 1)
                    if 0 <= j < len(runs)
                )
            ):
                start = d.pos(p)[0] + sign * (reach + 15)
                d.path((x, y + shift), (start, y + shift), net=d.net(p))
                d.port((start, y + shift), d.direction(p), d.net(p), length)
            elif reach or len(group) > 1:
                span = max(110, 10 * len(d.net(p)) + 15) if reach else length
                d.port((x, y), d.direction(p), d.net(p), span - abs(d.pos(p)[0] - x))
            else:
                # A short connector return need not match the length of
                # incoming signals whose duplicate names are removed.
                short = compact_page(d) and d.net(p) in d.spec["intent"]["returns"]
                d.port(p, length=0 if short else length)


def bank(d, row):
    refs = row["bus"]
    low = ground(d, refs[0])
    high = d.other(refs[0], low)
    height = up(max(d.span(r) for r in refs) / 2) + 20
    if any(
        link["returnBus"] and d.zone in link["zones"]
        for link in d.spec["intent"]["agentLayout"].get("links", [])
    ):
        height = max(height, tick((d.pitch + (40 if compact_page(d) else 50)) / 2))
    pitch = d.pitch + (5 if compact_page(d) else 15)
    d.parallel_bank(refs, high, low, 0, 0, pitch, height, -height)
    d.flag(high, (0, height))
    d.flag(low, (0, -height))


def shunts(d, row):
    refs = row["topToBottom"][0]
    g = ground(d, refs[0])
    for i, r in enumerate(refs):
        n = d.other(r, g)
        d.bias(r, n, 0, -i * d.pitch, 180)
        d.port(d.terminal(r, n))
    x = up(max(d.span(r) for r in refs) / 2) + 25
    d.shared_rail([d.terminal(r, g) for r in refs], "y", x)
    d.flag(g, (x, -(len(refs) - 1) * d.pitch))


def component_rows(heights, envelopes):
    """Minimum squared displacement under pairwise symbol and caption clearances.

    Subtracting the required gaps turns placement into isotonic regression.
    Only merge rows whose occupied envelopes would intersect.
    """
    if len(heights) != len(envelopes):
        raise ValueError("missing component envelope")
    blocks = []
    gaps = [0]
    for i, y in enumerate(heights):
        if i:
            gaps.append(gaps[-1] + up(envelopes[i - 1][1] + envelopes[i][0] + 5))
        blocks.append((y + gaps[i], 1))
        while len(blocks) > 1:
            a, m = blocks[-2]
            b, n = blocks[-1]
            if a * n >= b * m:
                break
            blocks[-2:] = [(a + b, m + n)]
    levels = [tick(total / count) for total, count in blocks for _ in range(count)]
    return [y - gap for y, gap in zip(levels, gaps)]


def series_fan(d, row, sizes):
    # Reserve space for actual inline components. Place the pull-up at the
    # actual tapped end. A local bypass is not a seventh signal lane.
    core = d.core
    sides = defaultdict(list)
    signals = set()
    used = {core}
    for a, b, c, e in row["inline"]:
        if not e.startswith(core + "."):
            a, b, c, e = e, c, b, a
        r = b.rsplit(".", 1)[0]
        sides[horizontal(d, e)].append((e, r, c, b))
        signals.add(e)
        used.add(r)
    g = ground(d, core)
    supply = single(d.networks(core) & set(d.supplies) - {g}, "power")
    extra = set(d.roles) - used
    taps = []
    for sign, lanes in sides.items():
        lanes.sort(key=lambda t: -d.pos(t[0])[1])
        pitch = d.pitch
        targets = None
        if compact_page(d):
            envelopes = []
            for pin, r, _, _ in lanes:
                angle = d.orient(r, d.net(pin), 180 if sign == 1 else 0)
                _, low, _, high = d.symbol(r, angle)[0]
                dims = sizes[d.refs[d.roles[r]]]
                envelopes.append((up(high) + dims["Designator"][1], up(-low) + max(10, dims["Name"][1])))
            targets = component_rows([d.pos(t[0])[1] for t in lanes], envelopes)
        # Reserve the complete label on the resistor side of a pull-up tee.
        longest = max(len(d.net(t[2])) for t in lanes)
        lead = up(max(d.span(t[1]) for t in lanes) / 2)
        turns = 25 + 15 * (len(lanes) // 2)
        inner = up(longest * 10 + lead + turns + 15)
        outer = up(max(len(d.net(t[3])) for t in lanes) * 10 + 15)
        end = sign * (max(abs(d.pos(t[0])[0]) for t in lanes) + inner)
        for i, (pin, r, near, far) in enumerate(lanes):
            n = d.net(pin)
            x, y = d.pos(pin)
            offset = i - (len(lanes) - 1) / 2
            target = y if offset == 0 else tick(-(pitch + 5) * offset)
            if targets is not None:
                target = targets[i]
            elbow = x + sign * (25 + 15 * (len(lanes) // 2 - int(abs(offset))))
            d.bias(r, n, end, target, 180 if sign == 1 else 0)
            d.path(pin, (elbow, y), (elbow, target))
            label_start = elbow
            d.port(far, length=outer)
            for pull in sorted(extra):
                if d.networks(pull) == {n, supply}:
                    tap = elbow + sign * 10
                    d.path((elbow, target), (tap, target), net=n)
                    label_start = tap
                    d.bias(pull, supply, tap, target + d.pitch)
                    d.path(d.terminal(pull, n), (tap, target))
                    taps.append(d.terminal(pull, supply))
                    extra.remove(pull)
            d.path((label_start, target), near, label=True)
    for pin in sorted(set(d.pinmap[core]) - signals):
        n = d.net(pin)
        x, y = d.pos(pin)
        sx = horizontal(d, pin)
        if n == g:
            d.path(pin, (x + sx * 10, y))
            d.flag(g, (x + sx * 10, y), length=25)
        elif n == supply:
            cap = single(extra, "local bypass")
            tap = x + sx * 15
            top = y + 2 * d.pitch + 30
            cx = tap - sx * 65
            d.bias(cap, supply, cx, top - 35)
            d.path(pin, (tap, y), (tap, top), (cx, top), d.terminal(cap, n))
            for pull_pin in taps:
                d.path(pull_pin, (d.pos(pull_pin)[0], top), (cx, top))
            d.flag(n, (tap, top))
            d.flag(g, d.terminal(cap, g), length=5)
        else:
            raise ValueError(("unassigned device pin", pin))


def loads(d, row):
    g = ground(d, d.core)
    low = -up(max(d.span(r) for r in d.roles if r != d.core) / 2) - 75
    bottom = []
    for p in d.pinmap[d.core]:
        n = d.net(p)
        s = horizontal(d, p)
        x, y = d.pos(p)
        if n == g:
            d.flag(n, p, d.direction(p), length=15)
            continue
        r = single((r for r in d.roles if r != d.core and n in d.networks(r)), "load")
        tap = x + s * (d.pitch + 20)
        d.bias(r, n, tap, low + 35)
        d.path(p, (tap, y), d.terminal(r, n))
        d.port((tap, y), d.direction(p), n, up(len(n) * 10 + 10))
        bottom.append(d.terminal(r, g))
    d.shared_rail(bottom, "x", low)
    d.flag(g, (d.pos(bottom[0])[0], low))


def contact(d, row):
    core = d.core
    g = ground(d, core)
    n = d.other(core, g)
    rail = single(
        set(d.spec["intent"]["rails"]) & set.union(*(d.networks(r) for r in d.roles)) - {g}, "pull supply"
    )
    switch = {}
    for net, sign in ((n, 1), (g, -1)):
        pins = d.terminals(core, net)
        y = sign * (d.pitch + 5)
        ends = []
        for p in pins:
            x, py = d.pos(p)
            tap = x + horizontal(d, p) * 20
            d.path(p, (tap, py), (tap, y))
            ends.append(tap)
        d.path((min(ends), y), (max(ends), y), net=net)
        switch[net] = min(ends), max(ends), y
    left, right, y = switch[n]
    bottom = switch[g][2]
    d.port((left, y), 180, n)
    d.flag(g, (left, bottom))
    x = left
    for r in sorted(set(d.roles) - {core}):
        pair = d.networks(r)
        if pair == {n, g}:
            cx = right + d.pitch
            d.bias(r, n, cx, 0)
            for net, level in ((n, y), (g, bottom)):
                d.path(d.terminal(r, net), (cx, level), (right, level))
        elif rail in pair:
            out = d.other(r, rail)
            px = x if out == n else right + d.pitch
            d.bias(r, rail, px, y + d.pitch)
            d.flag(rail, d.terminal(r, rail))
            d.path(d.terminal(r, out), (px, y))
            if out != n:
                d.port((px, y), 0, out, length=up(len(out) * 10 + 15))
        else:
            raise ValueError(("unknown contact branch", r))


def protection(d, row):
    g = ground(d, d.core)
    for _, near, far, _ in row["inline"]:
        r = near.rsplit(".", 1)[0]
        n = d.net(near)
        a, b = sorted(d.terminals(d.core, n), key=d.pos)
        x, y = d.pos(a)
        xx, yy = d.pos(b)
        if yy != y or not y:
            raise ValueError(("paired pins must face each other across body", a, b))
        via = (1 if y > 0 else -1) * (up(max(abs(t) for t in d.parts[d.core]["bbox"][1::2])) + 30)
        x0 = x - 25
        x1 = xx + 25
        d.port(a, length=up(len(n) * 10 + 60))
        d.path((x0, y), (x0, via), (x1, via), (x1, y), b)
        d.bias(r, n, x1 + d.pitch, y, 180)
        d.path((x1, y), near)
        d.port(far, length=up(len(d.net(far)) * 10 + 20))
    for p in d.pinmap[d.core]:
        if d.net(p) == g or d.net(p) in d.supplies:
            d.flag(d.net(p), p, d.direction(p), length=20)


def receptacle(d, row):
    """Connector with duplicated contacts, independent pull-downs and shell pads."""
    core = d.core
    g = ground(d, core)
    rails = set(d.spec["intent"]["rails"])
    signals = defaultdict(list)
    groups = defaultdict(list)
    for p in d.pinmap[core]:
        n = d.net(p)
        if n in rails:
            groups[horizontal(d, p), n].append(p)
        else:
            signals[n].append(p)
    for (s, n), pins in groups.items():
        pins.sort(key=lambda k: d.pos(k)[1])
        runs = []
        for p in pins:
            if not runs or d.pos(p)[1] - d.pos(runs[-1][-1])[1] > 15:
                runs.append([])
            runs[-1].append(p)
        for run in runs:
            x, y = d.pos(run[0])
            tap = x + s * (25 if n == g else 65)
            d.shared_rail(run, "y", tap)
            d.flag(n, (tap, y), 90 if y > 0 else 270, length=20)
    for i, (n, ps) in enumerate(sorted(signals.items(), key=lambda item: -max(d.pos(p)[1] for p in item[1]))):
        ps.sort(key=lambda p: -d.pos(p)[1])
        s = horizontal(d, ps[0])
        x, y = d.pos(ps[0])
        if len(ps) == 2:
            # Interleaved duplicated pairs require an unconnected X.
            tap = x + s * (15 + i * 15)
            d.shared_rail(ps, "y", tap)
            y = d.pos(ps[0 if i % 2 else 1])[1]
            d.port((tap, y), 0 if s > 0 else 180, n, length=up(len(n) * 10 + 15))
        else:
            pull = single((r for r in d.roles if r != core and n in d.networks(r)), "pull-down")
            opened = y > 0 and any(
                d.zone in link["zones"] for link in d.spec["intent"]["agentLayout"].get("links", [])
            )
            px = x + s * (135 if opened else 210 if y > 0 else 125)
            d.bias(pull, n, px, y + (d.pitch if opened else -d.pitch), 270 if opened else 90)
            d.path(ps[0], (px, y), label=True)
            d.path((px, y), d.terminal(pull, n))
            end = d.terminal(pull, g)
            if opened:
                ex, ey = d.pos(end)
                d.path(end, (ex, ey + 10))
                d.flag(g, (ex, ey + 10), 0)
            else:
                d.flag(g, end)


def supply(d, row):
    core = d.core
    stage = single(
        (
            stage
            for stage in d.spec["intent"]["agentLayout"]["stages"]
            if stage["switch"].startswith(core + ".")
        ),
        "switching stage",
    )
    sw = stage["switch"]
    coil = stage["via"][0].rsplit(".", 1)[0]
    g = ground(d, core)
    output = stage["output"]
    vin = single(stage["inputs"], "supply input")

    def cap(n):
        return single((r for r in d.roles if d.networks(r) == {n, g}), "local supply bypass")

    cin, cout = cap(vin), cap(output)
    compact = compact_page(d)
    left = min(d.pos(p)[0] for p in d.pinmap[core]) - (65 if compact else 85)
    x, y = d.pos(sw)
    lx = x + up(11 * len(d.net(sw)) + 30)
    right = lx + (60 if compact else 70)
    d.bias(coil, d.net(sw), lx, y, 180)
    d.path(sw, stage["via"][0], label=True)
    low = y - d.pitch - (0 if compact else 10)
    d.bias(cin, vin, left, low)
    d.bias(cout, output, right, low)
    inputs = sorted(d.terminals(core, vin), key=lambda p: d.pos(p)[1])
    level = d.pos(inputs[0])[1]
    d.path(inputs[0], (left, level), d.terminal(cin, vin))
    for p in inputs[1:]:
        elbow = d.pos(p)[0] - 20
        d.path(p, (elbow, d.pos(p)[1]), (elbow, level))
    d.flag(vin, (left, level), length=30)
    d.path(stage["via"][1], (right, y), d.terminal(cout, output))
    d.shared_rail([d.terminal(r, g) for r in (cin, cout)], "x", low - 40)
    d.flag(g, (tick((left + right) / 2), low - 40))
    gp = d.terminals(core, g)
    tx = max(d.pos(p)[0] for p in gp) + 30
    d.shared_rail(gp, "y", tx)
    d.flag(g, (tx, max(d.pos(p)[1] for p in gp)), 0, length=25)
    taken = set(inputs + gp + [sw] + stage["directTaps"])
    top = y
    for p in stage["directTaps"]:
        py = d.pos(p)[1]
        d.path(p, (right, py), (right, y))
        top = max(top, py)
    for fb in stage["feedback"]:
        if fb["pin"] in taken:
            continue
        p = fb["pin"]
        taken.add(p)
        arms = set(fb["upper"]) & d.roles.keys()
        upper = next((group for group in row.get("leftToRight", []) if set(group) == arms), sorted(arms))
        if not upper:
            raise ValueError(("missing upper feedback arm", fb["pin"]))
        lower = single(set(fb["lower"]) & d.roles.keys(), "lower feedback arm")
        cx = d.pos(p)[0] - 25
        mid = d.pos(p)[1] + d.pitch + 20
        if any(
            link["power"] and link["net"] == vin and link["zones"][1] == d.zone
            for link in d.spec["intent"]["agentLayout"].get("links", [])
        ):
            mid = max(mid, level + 125)
        top = mid + (80 if compact else 100)
        d.path(p, (cx, d.pos(p)[1]), (cx, mid))
        lower_x = left - (45 if compact else 75)
        d.bias(lower, fb["node"], lower_x, mid - 45)
        d.path(d.terminal(lower, fb["node"]), (lower_x, mid), (cx, mid))
        d.flag(g, d.terminal(lower, g), length=15)
        for i, r in enumerate(upper):
            d.bias(r, output, 10 + i * (d.pitch + (15 if compact else 30)), tick((mid + top) / 2))
        lo = [d.terminal(r, fb["node"]) for r in upper]
        hi = [d.terminal(r, output) for r in upper]
        d.shared_rail(lo, "x", mid)
        d.shared_rail(hi, "x", top)
        d.path((cx, mid), (d.pos(lo[0])[0], mid), net=fb["node"])
        d.path((d.pos(hi[-1])[0], top), (right, top), (right, y), net=output)
    d.flag(output, (right, top), length=20)
    for p in sorted(set(d.pinmap[core]) - taken):
        xx, yy = d.pos(p)
        bend = xx + 15 * horizontal(d, p)
        d.path(p, (bend, yy), (bend, yy + 40))
        d.port((bend, yy + 40), d.direction(p), d.net(p), length=up(len(d.net(p)) * 10 + 10))


def draw(d, row, sizes):
    if d.core:
        fy = row.get("flipY", False)
        d.put(d.core, 0, 0, 180 if fy else 0, row.get("flipX", False) != fy)
    methods = {
        "fan": fan,
        "bank": bank,
        "seriesFan": lambda d, row: series_fan(d, row, sizes),
        "supply": supply,
        "contact": contact,
        "loads": loads,
        "protection": protection,
        "receptacle": receptacle,
        "shunts": shunts,
    }
    methods[row["draw"]](d, row)
    # Distributed rails can split only with visible labels. The declared local
    # conductor groups and confirmed owners remain independently mandatory.
    labels = Counter(w["net"] for w in d.wires if w["label"])
    labels.update(m["net"] for m in d.marks)
    for n, count in sorted(labels.items()):
        if count > 1 and n in d.spec["intent"]["rails"]:
            d.island(n, "Separate marked supply taps at distinct pin groups")
    return d.finish()
