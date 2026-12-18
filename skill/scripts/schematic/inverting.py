"""Discover and compose parallel feedback cells. Preserve every unnamed port at a partial cut."""

from collections import defaultdict

from layout import topology
from orthogonal import tick, up
from structures import pair


def detect(spec):
    """Only pair explicit inverting and output terminals of the same channel."""
    n = topology(spec)
    links = defaultdict(list)
    ir = spec["connectivity"]["components"]
    for c in ir:
        keys = [c["id"] + "." + p["number"] for p in c["pins"]]
        if len(keys) == 2 and all(k in n for k in keys) and n[keys[0]] != n[keys[1]]:
            links[frozenset(map(n.get, keys))].append(c["id"])
    loops = []
    for c in ir:
        names = defaultdict(list)
        for pin in c["pins"]:
            names[pin["name"].upper()].append(c["id"] + "." + pin["number"])
        from semantics import amplifier_channels

        for row in amplifier_channels({q: n for n, ps in names.items() for q in ps}):
            a, b, h = (row[k] for k in ("output", "sense", "reference"))
            if not all(k in n for k in [a, b, h]) or len({n[a], n[b], n[h]}) != 3:
                continue
            arms = links.get(frozenset([n[a], n[b]]))
            if arms:
                loops.append(dict(sense=b, output=a, reference=h, parallel=sorted(arms)))
            else:
                # A series-only feedback path must have an exclusive interior node.
                from collections import Counter

                degree = Counter(n.values())
                mids = [
                    v
                    for v, count in degree.items()
                    if v.startswith("$")
                    and count == 2
                    and v not in (n[a], n[b])
                    and frozenset((v, n[a])) in links
                    and frozenset((v, n[b])) in links
                ]
                if mids:
                    loops.append(dict(sense=b, output=a, reference=h, parallel=[]))
    return sorted(loops, key=lambda row: row["output"])


def compose(d, stages):
    """Input chains are in electrical order. Each output tap may feed the next stage as well."""
    loops = d.policy["loops"]
    if len(loops) != len(stages):
        raise ValueError("stage loop count")
    step = up(max([40] + [d.span(r) for r in d.roles if len(d.pinmap[r]) == 2]) + 25) + d.variation % 2 * 10
    margin = 25
    if d.variation >= 4:
        step -= 15
        margin = 15 + 5 * (d.variation // 2 - 2)
    refs = defaultdict(list)
    power = defaultdict(list)
    cursor = 0
    previous = None
    edges = []
    # Sections of one package may omit the supply pins on all but one symbol.
    # Measure height relative to each inverting input before drawing either loop.
    families = d.spec.get("instances", {})
    heights = {}

    def family(stage, loop):
        key = d.roles[stage["core"]]
        return families.get(key, {}).get("physical", key), len(loop["parallel"])

    for stage, loop in zip(stages, loops):
        c = stage["core"]
        inv, out, ref = (loop[k] for k in ("sense", "output", "reference"))
        angle = d.orient_core(c, [(inv, 180), (out, 0), (ref, 180)])
        rise = max(d.mapped(p, angle)[1] for p in d.pinmap[c]) - d.mapped(inv, angle)[1]
        group = family(stage, loop)
        heights[group] = max(heights.get(group, rise), rise)
    for i, (stage, loop) in enumerate(zip(stages, loops)):
        c = stage["core"]
        inv, out, ref = [loop[k] for k in ["sense", "output", "reference"]]
        if not all(q.rsplit(".", 1)[0] == c for q in (inv, out, ref)):
            raise ValueError("foreign feedback terminal")
        if i and stage.get("start"):
            previous = None
            cursor += max(120, step * 2)
        chain = stage["inputs"]
        tap = stage.get("branches", [])
        n = d.net(inv)
        for r in reversed(chain):
            n = d.other(r, n)
        if previous is not None and previous != n:
            raise ValueError(("broken stage chain", previous, n))
        if previous is None and not n.startswith("$"):
            d.port((cursor, 0), 180, n)
        for r in chain:
            pair(d, r, n, (cursor, 0), (cursor + step, 0))
            cursor += step
            n = d.other(r, n)
        angle = d.orient_core(c, [(inv, 180), (out, 0), (ref, 180)])
        x, y, a = d.mapped(inv, angle)
        ox, oy, b = d.mapped(out, angle)
        if (a, b) != (180, 0):
            raise ValueError("opposed terminals required")
        extra = stage.get("legs", [])
        for j, leg in enumerate(extra, 1):
            level = j * 45
            node = n
            for m, r in enumerate(reversed(leg)):
                pair(d, r, node, (cursor - m * step, level), (cursor - (m + 1) * step, level))
                node = d.other(r, node)
            d.port((cursor - len(leg) * step, level), 180, node)
        arms = stage.get("returns", [])
        extra_width = up(max(0, max([0] + [len(arm) * step for arm in arms]) - (ox - x + margin * 2)) / 2)
        center = cursor + margin + extra_width - x
        d.put(c, center, -y, angle)
        left = cursor
        right = center + ox + margin + extra_width
        h = oy - y
        d.path(inv, (left, 0))
        d.path(out, (right, h))
        for p in d.pinmap[c]:
            if p in (inv, out, ref):
                continue
            if d.net(p) not in d.spec["intent"]["rails"]:
                raise ValueError(("unknown auxiliary pin", p))
            power[d.net(p)].append(p)
        top = heights[family(stage, loop)] + 60 + 10 * ((d.variation % 4) // 2)
        top = max(top, len(extra) * 45 + 40)
        arms = loop["parallel"]
        if (not arms and not stage.get("returns")) or right - left < max(
            [d.span(r) for r in arms] + [0]
        ) + 10:
            raise ValueError("feedback clearance")
        highest = top + 45 * (len(arms) + len(stage.get("returns", [])) - 1)
        edges.append((left, right, highest))
        d.path((left, 0), (left, highest), net=n)
        previous = d.net(out)
        d.path((right, h), (right, highest), net=previous)
        for j, r in enumerate(arms):
            height = top + 45 * j
            if d.networks(r) != {n, previous}:
                raise ValueError(("feedback endpoints", r))
            pair(d, r, n, (left, height), (right, height))
        for j, branch in enumerate(stage.get("returns", []), len(arms)):
            level = top + 45 * j
            node = n
            xs = [tick(left + (right - left) * u / len(branch)) for u in range(len(branch) + 1)]
            for r, xa, xb in zip(branch, xs, xs[1:]):
                pair(d, r, node, (xa, level), (xb, level))
                node = d.other(r, node)
            if node != previous:
                raise ValueError(("wrong series feedback", branch))
        refs[d.net(ref)].append(ref)
        cursor = right
        if tap:
            # Keep a complementary output above the next series link.
            branch = i + 1 < len(stages) and not stages[i + 1].get("start")
            level = top - 45 if branch else h
            name = previous
            for r in tap:
                pair(d, r, name, (cursor, level), (cursor + step, level))
                cursor += step
                name = d.other(r, name)
            if not name.startswith("$"):
                d.port((cursor, level), 0, name)
            else:
                d.path((cursor, level), (cursor + 10, level), net=name)
        if i + 1 < len(stages) and not stages[i + 1].get("start"):
            nxt = stages[i + 1]
            clearance = 20
            for branch in nxt.get("legs", []):
                source = d.net(loops[i + 1]["sense"])
                for r in reversed(branch):
                    source = d.other(r, source)
                clearance = max(
                    clearance, up(15 + len(source) * 10 + (len(branch) - len(nxt["inputs"])) * step)
                )
            cursor = right + clearance
            d.path((right, h), (cursor, h), (cursor, 0), net=previous)
        elif not tap:
            if previous.startswith("$"):
                d.path((right, h), (right + 15, h), net=previous)
            else:
                d.port((right, h), 0, previous)
    roof = max(e[2] for e in edges)
    for i, stage in enumerate(stages):
        if not stage.get("outer"):
            continue
        j = next(j for j, s in enumerate(stages) if s["core"] == stage["outer"])
        left = edges[i][0]
        right = edges[j][1]
        roof += 55
        net = d.net(loops[i]["sense"])
        d.path((left, edges[i][2]), (left, roof), net=net)
        d.path((right, edges[j][2]), (right, roof), net=d.net(loops[j]["output"]))
        chain = stage["via"]
        for t, r in enumerate(chain):
            x = tick(left + t * (right - left) / len(chain))
            end = tick(left + (t + 1) * (right - left) / len(chain))
            pair(d, r, net, (x, roof), (end, roof))
            net = d.other(r, net)
        if net != d.net(loops[j]["output"]):
            raise ValueError("cross-stage return endpoint")
    lowest = min(y for x, y, a in d.pins.values())
    for rail, pins in power.items():
        angles = {d.direction(p) for p in pins}
        if len(angles) != 1:
            raise ValueError(("conflicting supply orientations", rail))
        angle = next(iter(angles))
        if len(pins) == 1 or angle == 90:
            for pin in pins:
                d.flag(rail, pin, angle)
            if len(pins) > 1:
                d.island(
                    rail,
                    "Each positive supply pin lies inside a separate feedback envelope. A trunk would cut both returns.",
                )
        elif angle == 270:
            d.shared_rail(pins, "x", lowest - 25)
            d.flag(rail, (d.pos(pins[0])[0], lowest - 25), 270)
        else:
            raise ValueError("non-vertical supply")
    for j, (rail, pins) in enumerate(refs.items()):
        low = lowest - 90 - 35 * j
        points = []
        for pin in pins:
            x, y = d.pos(pin)
            x -= 15
            d.path(pin, (x, y), (x, low))
            points.append((x, low))
        d.path(*points, net=rail)
        if not rail.startswith("$"):
            if rail in d.spec["intent"]["rails"]:
                d.flag(rail, points[0], 180)
            else:
                d.port(points[0], 180, rail)
        else:
            d.path(points[0], (points[0][0] - 15, low), net=rail)


def compose_chain(spec, loops, preferred=()):
    """Decompose parallel RC and series arms, then order acyclic cascades by real incidence."""
    from catalogue import number_key

    n = topology(spec)
    rails = set(spec["intent"]["rails"])
    by = defaultdict(set)
    degree = defaultdict(int)
    for p, v in n.items():
        by[p.rsplit(".", 1)[0]].add(v)
        degree[v] += 1
    cores = {t["output"].rsplit(".", 1)[0] for t in loops}
    outs = {n[t["output"]]: t for t in loops}
    if len(outs) != len(loops) or len(cores) != len(loops):
        return
    free = set(by) - cores - {r for t in loops for r in t["parallel"]}
    if any(len(by[r]) != 2 for r in free):
        return

    def walk(node, first):
        seq = []
        while first is not None:
            free.remove(first)
            seq.append(first)
            node = next(iter(by[first] - {node}))
            if node in outs or not node.startswith("$") or degree[node] != 2:
                break
            first = next((k for k in free if node in by[k]), None)
        return node, seq

    links = {}
    rows = {}
    for out, loop in outs.items():
        core = loop["output"].rsplit(".", 1)[0]
        sense = n[loop["sense"]]
        paths = []
        returns = []
        for r in sorted([k for k in free if sense in by[k]], key=number_key):
            if r not in free:
                continue
            origin, path = walk(sense, r)
            if origin == out:
                returns.append(path)
            elif origin in rails or (origin.startswith("$") and origin not in outs):
                return
            else:
                paths.append((origin, path[::-1]))
        if not paths or sum(a in outs for a, _ in paths) > 1:
            return
        paths.sort(key=lambda t: (t[0] not in outs, t[0] not in preferred, len(t[1])))
        source, main = paths[0]
        if source in outs:
            if source in links:
                return
            links[source] = out
        rows[out] = dict(
            kind="inverting",
            core=core,
            inputs=main,
            legs=[rs for _, rs in paths[1:]],
            returns=returns,
            members=[core, *loop["parallel"], *sum(returns, []), *sum([s for a, s in paths], [])],
            branches=[],
        )
    # A cycle with a single independent source has a unique outer return.
    seen = set()
    for start in list(links):
        if start in seen:
            continue
        chain = []
        node = start
        while node in links and node not in chain and node not in seen:
            chain.append(node)
            node = links[node]
        seen.update(chain)
        if node not in chain:
            continue
        cycle = chain[chain.index(node) :]
        entries = [v for v in cycle if rows[v]["legs"]]
        if len(entries) != 1:
            return
        target = entries[0]
        last = next(k for k in cycle if links[k] == target)
        links.pop(last)
        dest = rows[target]
        dest["outer"] = rows[last]["core"]
        dest["via"] = dest["inputs"][::-1]
        dest["inputs"] = dest["legs"].pop(0)
    stages = []
    ordered = []
    for start in (k for k in outs if k not in links.values()):
        rows[start]["start"] = "yes"
        key = start
        while key is not None:
            if key not in rows:
                return
            stage = rows.pop(key)
            stages.append(stage)
            ordered.append(outs[key])
            left = [k for k in free if key in by[k]]
            if len(left) > 1:
                return
            if left:
                dest, tail = walk(key, left[0])
                if dest.startswith("$"):
                    return
                stage["branches"] = tail
                stage["members"] += tail
            key = links.get(key)
    if rows or free:
        return
    paths = []
    for i, stage in enumerate(stages):
        for branch in stage["returns"]:
            paths.append([ordered[i]["sense"], *branch, ordered[i]["output"]])
        if stage.get("outer"):
            key = next(t["output"] for t in ordered if t["output"].split(".")[0] == stage["outer"])
            paths.append([ordered[i]["sense"], *stage["via"], key])
    return dict(core=[s["core"] for s in stages], stages=stages, loops=ordered, paths=paths)
