"""Compose multiple-output controllers with series links, shared banks and a switched output.
Roles come from the declared signal paths, supply domains and the two-terminal graph.
"""

from collections import defaultdict

from orthogonal import move, tick, up
from structures import choose, pair


def discover(d):
    # Find a fork with two similar paths from the same IC to two separate devices
    # followed by a common output element. A type name or part number is insufficient.
    paths = [p for p in d.policy.get("paths", []) if len(p) >= 4]
    if len(paths) != 2 or paths[0][-1] != paths[1][-1] or paths[0][-4] != paths[1][-4]:
        return None
    a, b = paths[0][-4], paths[0][-1]
    legs = [p[-2] for p in paths]
    if not d.policy.get("parallelGroups") or len(set(legs)) != 2:
        return None
    common = d.networks(b) & d.networks(legs[0]) & d.networks(legs[1])
    if len(common) != 1:
        return None
    (middle,) = common
    out = d.other(b, middle)
    banks = {frozenset(d.networks(rs[0])): rs for rs in d.policy["parallelGroups"]}
    for domain in d.policy.get("railDomains", []):
        hi, lo = domain["supply"], domain["returnNet"]
        if frozenset((out, lo)) not in banks or frozenset((hi, lo)) not in banks:
            continue
        (high,) = [q for q in legs if hi in d.networks(q)]
        (low,) = [q for q in legs if lo in d.networks(q)]
        return a, b, high, low, middle, out, hi, lo, banks


def fan(d, r):
    return [p for p in d.pinmap[r] if d.net(p) not in d.spec["intent"]["rails"]]


def split_graph(d):
    by = defaultdict(list)
    for r in d.roles:
        if len(d.pinmap[r]) == 2:
            by[frozenset(d.networks(r))].append(r)
    return by


def shunt_columns(d, legs, high, low, start, level, bottom, pitch):
    for j, leg in enumerate(legs):
        x = start - j * pitch
        last = level
        n = high
        for k, r in enumerate(leg, 1):
            y = tick(level + (bottom - level) * k / len(leg))
            pair(d, r, n, (x, last), (x, y))
            n = d.other(r, n)
            last = y
        if n != low:
            raise ValueError("wrong shunt return")
    end = start - (len(legs) - 1) * pitch
    d.path((start, level), (end, level), net=high)
    d.path((start, bottom), (end, bottom), net=low)
    return end


def output_bank(d, stage, x, upper, lower, graph, step):
    _, element, _, _, middle, out, hi, lo, banks = stage
    bypass = banks[frozenset((hi, lo))]
    series = [[r] for r in banks[frozenset((out, lo))]]
    for ends, rs in graph.items():
        if out not in ends or middle in ends or lo in ends:
            continue
        (joint,) = ends - {out}
        tail = graph.get(frozenset((joint, lo)), [])
        if len(rs) == len(tail) == 1:
            series.append([rs[0], tail[0]])
    right = x - 145
    top = upper + 25
    spine = right + 80
    pitch = max(50, d.pitch - 5)
    end = shunt_columns(d, [[r] for r in bypass], hi, lo, right, top, top - 90, pitch)
    bottom = lower - 40
    other = shunt_columns(d, series, out, lo, right, 0, bottom, pitch)
    d.path((x, upper), (x, top), (right, top), net=hi)
    d.flag(hi, (right, top), 90, 10)
    d.path((x, lower), (x, bottom), (right, bottom), net=lo)
    d.path((end, top - 90), (other - 30, top - 90), (other - 30, bottom), (other, bottom), net=lo)
    d.flag(lo, (right, bottom), 270, 10)
    pair(d, element, middle, (spine + 25, 0), (right + 30, 0))
    d.path((spine + 25, 0), (spine + 25, 30), (x, 30), net=middle)
    d.path((right + 30, 0), (right + 15, 0), net=out)
    d.path((right + 15, 0), (right, 0), net=out, label=True)


def switch_pair(d, stage, graph, step):
    driver, _, high, low, middle, _, hi, lo, _ = stage
    north, south = up(d.symbol(driver)[0][3]) + 60, -up(-d.symbol(driver)[0][1]) - 35
    x = -up(-d.symbol(driver)[0][0]) - step * 3 - 20

    def row(core, supply, base, upper, lower):
        # Rotate the common drain group to the upper edge even for non-standard pin numbering.
        angle = d.orient_core(core, [(p, 90) for p in d.terminals(core, supply)])
        d.put(core, x, base, angle)
        d.shared_rail(d.terminals(core, supply), "x", upper)
        ret = middle if core == high else lo
        (gate,) = [n for n in d.networks(core) if n not in {middle, hi, lo, d.common}]
        p = d.terminal(core, gate)
        xg, yg = d.pos(p)
        gy = yg - 15
        d.path(p, (xg, gy))
        d.shared_rail(d.terminals(core, ret), "x", lower)
        if core == low:
            for k in d.terminals(core, d.common):
                a, b = d.pos(k)
                d.path(k, (a, b - 30))
                d.flag(d.common, (a, b - 30), 180, 50)
                d.island(d.common, "Kelvin return remains distinct from the power rail")
        resistors = [(t, r) for t in d.pinmap[driver] for r in graph.get(frozenset((gate, d.net(t))), [])]
        resistors.sort(key=lambda z: -d.pos(z[0])[1])
        if len(resistors) != 2:
            raise ValueError(("drive branches", core))
        shared = xg + 35
        offsets = [gy + 15, gy - 25] if core == high else [gy, gy - 40]
        for j, (pin, r) in enumerate(resistors):
            u, v = d.pos(pin)
            bend = u - 30 - 10 * (j if core == high else 1 - j)
            yy = offsets[j]
            a = (bend - 10, yy)
            d.path(pin, (bend, v), (bend, yy), a)
            pair(d, r, d.net(pin), a, (shared, yy))
        d.path((shared, offsets[0]), (shared, offsets[-1]), net=gate)
        d.path((xg, gy), (shared, gy), net=gate)

    top = north + 65
    bottom = south - 75
    row(high, hi, north, top, 30)
    row(low, middle, south, -25, bottom)
    d.path((x, 30), (x, -25), net=middle)
    output_bank(d, stage, x, top, bottom, graph, step)
    return x, top, bottom


def align_groups(d, stage):
    """Solve the power path first. Remaining peripheral nets route around its occupied strips."""
    driver, _, high, low, middle, out, hi, _lo, _ = stage
    graph = split_graph(d)
    (logic,) = set(d.policy["core"]) - {driver, high, low, stage[1]}
    chains = [row for row in d.policy["paths"] if logic in row and driver in row]
    links = [row[row.index(driver) - 1] for row in chains]
    want = [(p, 0) for p in d.pinmap[driver] if any(d.net(p) in d.networks(r) for r in links)]
    d.put(driver, 0, 0, d.orient_core(driver, want))
    step = 60 + 5 * (d.variation % 2)
    x, top, bottom = switch_pair(d, stage, graph, step)
    connectors = d.spec["intent"]["signals"]
    (source,) = [n for n in connectors if n != out]
    (signal,) = [row[row.index(logic) - 1] for row in chains if row.index(logic)]
    drive = step * 4
    d.put(logic, drive, -10, d.orient_core(logic, [(p, 180) for p in fan(d, logic)]))
    for r in links:
        (n,) = d.networks(r) & d.networks(driver)
        y = d.pos(d.terminal(driver, n))[1]
        d.bias(r, n, step * 2 + 20, -45 if y < 0 else -5, 180)

    d.bias(signal, source, drive + 65, 65, 0)
    pull = choose(d, source, d.common)
    d.bias(pull, source, drive + 105, 15)
    d.port((drive + 105, 65), 0, source, 40)
    # Two independent supply domains with their own filtering components.
    supplies = []
    for dom in d.policy["railDomains"]:
        n = dom["supply"]
        if n == hi:
            continue
        (feed,) = [r for r in d.roles if n in d.networks(r)]
        rail = d.other(feed, n)
        is_control = rail in d.networks(logic)
        supply_y = bottom - 10 if is_control else top + 10
        bank = graph[frozenset((rail, d.common))]
        start = drive + 65 if is_control else drive + 55
        d.bias(feed, n, drive + 115, supply_y, 0)
        p = d.terminal(feed, n)
        tip = move(d.pos(p), d.direction(p), 5)
        d.path(p, tip)
        d.mark(n, tip, "net_port_bi", d.direction(p))
        shunt_columns(
            d,
            [[r] for r in bank],
            rail,
            d.common,
            start,
            supply_y,
            supply_y + 85 if is_control else supply_y - 85,
            step,
        )
        supplies.append((rail, supply_y))
        if not is_control:
            d.flag(d.common, (start - step, supply_y - 85), 270, 10)
    # Fit branch families according to which side of the controller hosts their supply pin.
    remaining = set(d.roles) - {r for r, k in d.roles.items() if k in d.parts}
    for ends, rs in graph.items():
        if not set(rs) <= remaining:
            continue
        if len(rs) < 2:
            continue
        (a,) = [n for n in ends if n not in (middle, d.common)]
        p = d.terminal(driver, a)
        sign = d.direction(p)
        if sign == 180:
            start = x + 70
            y = top - 30 if middle in ends else -55
            for j, r in enumerate(rs):
                d.bias(r, a, start + j * step, y, 270 if middle in ends else 90)
            if middle not in ends:
                d.flag(d.common, (start, -85), 270, 10)
        else:
            for j, r in enumerate(rs):
                d.bias(r, a, step + 45 + j * step, -130)
            d.flag(d.common, (step + 45, -170), 270, 10)
        remaining.difference_update(rs)
    # Remaining series feeds follow the unique supply-to-bootstrap chain and enable input.
    rail, y = next((n, y) for n, y in supplies if n in d.networks(driver))
    (enable,) = [r for r in remaining if rail in d.networks(r) and d.other(r, rail) in d.networks(driver)]
    d.bias(enable, rail, step + 55, 60)
    remaining.remove(enable)
    last = rail
    for i in range(len(remaining)):
        (r,) = [k for k in remaining if last in d.networks(k)]
        if i < 2:
            d.bias(r, last, step + 20 - i * (step + 15), 105, 0)
        else:
            d.bias(r, last, -30, top - 30, 270)
        last = d.other(r, last)
        remaining.remove(r)
    d.flag(d.common, d.terminal(pull, d.common), 270, 15)

    return supplies, source, drive
