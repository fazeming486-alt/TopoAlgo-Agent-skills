"""Rejoin temporary anonymous cuts between local layouts on ONE sheet using only physical wires."""

from collections import defaultdict
from itertools import combinations, pairwise
from random import Random

from atlas import reconcile
from audit import compact, edges, islands, review
from automatic import assemble, signature
from geometry import flag_area, flag_caption, label_area
from layout import box, on, topology
from orthogonal import cells, grow, search
from partition import adaptive_partition


def bridges(spec):
    membership = {r: z for z, g in spec["intent"]["roles"].items() for r in g.values()}
    nodes = defaultdict(lambda: defaultdict(list))
    for t, n in topology(spec).items():
        nodes[n][membership[t.rsplit(".", 1)[0]]].append(t)
    return {n: dict(d) for n, d in nodes.items() if len(d) > 1}


def arrange(spec, choices, order, rounds=100):
    """Evaluate legal packings before routing. Minimize estimated interconnect span and backtracking."""
    links = {n: d for n, d in bridges(spec).items() if n.startswith("$")}
    rand = Random(84)
    seq = list(order)
    plans = {}
    for trial in range(rounds):
        if trial:
            rand.shuffle(seq)
        for _, rects in adaptive_partition(spec, {k: choices[k] for k in seq}):

            def centre(z):
                l, b, r, t = rects[z]
                return (l + r) / 2, (b + t) / 2

            length = 0
            for groups in links.values():
                x, y = zip(*map(centre, groups))
                length += max(x) - min(x) + max(y) - min(y)
            drift = sum(max(0, centre(a)[0] - centre(b)[0]) for a, b in pairwise(order))
            value = length + drift * 0.6
            key = signature(rects)
            plans[key] = (value, rects)
    return sorted(plans.values(), key=lambda c: c[0])


def connect(plan, spec, variant):
    links = bridges(spec)
    lines = edges(plan)
    roots, crossings = islands(lines)
    avoid = {tuple(pt[:2]) for pt in plan["pins"].values()}
    for i, j in crossings:
        avoid.update(set(cells(*lines[i][:2])) & set(cells(*lines[j][:2])))
    trees = defaultdict(lambda: defaultdict(set))
    boxes = [v["bbox"] for v in plan["parts"].values()]
    # search expands each box by two raw. Text can lie flush on a baseline.
    boxes.extend(grow(box(t["bbox"]), -2.25) for t in plan["predicted"])
    boxes.extend(label_area(w) for w in plan["wires"] if w["label"])
    boxes.extend(area for m in plan["marks"] for area in [flag_area(m), flag_caption(m)])
    for i, (a, b, n, z) in zip(roots, lines):
        if n.startswith("$") and n in links:
            trees[n][i].update(set(cells(a, b)) - avoid)
    l, b, r, t = spec["intent"]["sheet"]
    limits = [l + 10, b + 10, r - 10, t - 10]
    boxes.extend(spec["intent"]["keepouts"])
    for q in plan["parts"].values():
        q["zone"] = "page"
    for q in plan["wires"] + plan["marks"]:
        q["zone"] = "page"
    plan["frames"] = {"page": dict(rect=[l + 5, b + 5, r - 5, t - 5], title="")}
    plan["exceptions"] = [["page", n, reason] for _, n, reason in plan["exceptions"]]
    for n, d in links.items():
        if n.startswith("$"):
            plan["groups"].append(sorted(sum(d.values(), [])))
        elif n in spec["intent"]["rails"]:
            plan["exceptions"].append(
                ["page", n, "Local rail groups separated by cascades: " + ", ".join(sorted(d))]
            )
        else:
            raise ValueError(("undeclared boundary", n))

    def key(n):
        pts = set.union(*trees[n].values())
        xs, ys = zip(*pts)
        return (max(xs) - min(xs) + max(ys) - min(ys)) * (-1 if variant % 2 else 1), n

    joins = []
    for n in sorted(trees, key=key):
        groups = list(trees[n].values())
        while len(groups) > 1:

            def distance(x, y):
                return min(abs(a - c) + abs(b - d) for a, b in groups[x] for c, d in groups[y])

            i, j = min(combinations(range(len(groups)), 2), key=lambda v: distance(*v))
            if len(groups[j]) > len(groups[i]):
                i, j = j, i
            path = search(
                None,
                groups[j],
                boxes,
                plan["wires"],
                plan["pins"].values(),
                n,
                limits,
                starts=groups[i],
                cross=[8, 14, 24][(variant // 2) % 3],
                weight=1.7,
            )
            if len(path) < 2:
                raise ValueError(("ambiguous bridge", n))
            joins.append(dict(net=n, path=path))
            plan["wires"].append(dict(zone="page", points=path, net=n, label=False))
            merged = groups[i] | groups[j]
            for a, b in pairwise(path):
                merged.update(cells(a, b))
            groups = [q for k, q in enumerate(groups) if k not in (i, j)] + [merged]
    return joins


def prune_tails(plan):
    """Peel unused escape stubs after joining. Interior X crossings are not vertices."""
    from collections import deque

    from audit import neighbours

    lines = edges(plan)
    anchors = {tuple(v[:2]) for v in plan["pins"].values()}
    anchors.update((m["x"], m["y"]) for m in plan["marks"])
    nodes = [{a, b} for a, b, *_ in lines]
    for i, j in neighbours([row[:2] for row in lines]):
        for x, y in ((i, j), (j, i)):
            for pt in lines[x][:2]:
                if on(pt, *lines[y][:2]):
                    if lines[x][2] != lines[y][2]:
                        raise ValueError(("short before cleanup", pt))
                    nodes[y].add(pt)
    adj = defaultdict(set)
    fragments = []
    for pts, wire, (a, b, *_) in zip(nodes, plan["wires"], lines, strict=True):
        pts.update(q for q in anchors if on(q, a, b))
        if wire["label"]:
            anchors.update(pts)
            continue
        for u, v in pairwise(sorted(pts)):
            adj[u].add(len(fragments))
            adj[v].add(len(fragments))
            fragments.append(dict(wire, points=[u, v]))
    pending = deque(k for k in adj if len(adj[k]) == 1)
    removed = []
    while pending:
        k = pending.popleft()
        if k in anchors or len(adj[k]) != 1:
            continue
        idx = adj[k].pop()
        wire = fragments[idx]
        u, v = wire["points"]
        other = u if v == k else v
        removed.append(dict(net=wire["net"], start=k, end=other))
        fragments[idx] = None
        adj[other].remove(idx)
        if len(adj[other]) == 1:
            pending.append(other)
    labels = [w for w in plan["wires"] if w["label"]]
    return compact(dict(plan, wires=[w for w in fragments if w] + labels)), removed


def solve(spec, choices, rects, variant):
    plan = assemble(choices, rects, {z: dict(title=z) for z in choices})
    joins = connect(plan, spec, variant)
    plan = compact(plan)
    reconcile(spec, {"page": plan})
    plan, removed = prune_tails(plan)
    report = review(spec, plan, texts=dict(items=plan["predicted"]))
    report["removedTails"] = removed
    if not report["errors"]:
        report["projection"] = reconcile(spec, {"page": plan})
    return plan, joins, report


def stage_columns(spec, choices, levels):
    """Fold adjacent functional levels only. Preserve both channel order and local dependencies."""
    from itertools import product

    from orthogonal import tick

    l, b, r, t = spec["intent"]["sheet"]
    margins = 22
    width = r - l - 2 * margins
    height = t - b - 2 * margins
    flat = sum(levels, [])
    if sorted(flat) != sorted(choices):
        raise ValueError("incomplete stage inventory")
    candidates = []
    links = {n: q for n, q in bridges(spec).items() if n.startswith("$")}
    for breaks in product((0, 1), repeat=len(levels) - 1):
        columns = [levels[0][:]]
        for split, level in zip(breaks, levels[1:]):
            if split:
                columns.append([])
            columns[-1].extend(level)
        widths = [max(choices[z]["w"] for z in col) for col in columns]
        if sum(widths) + 20 * (len(columns) - 1) > width:
            continue
        xgap = tick((width - sum(widths)) / max(1, len(columns) - 1))
        for gap in [20, 45, 75, 105]:
            heights = [sum(choices[z]["h"] for z in col) + gap * (len(col) - 1) for col in columns]
            if max(heights) > height:
                continue
            for align in [0, 1, 2]:
                rects = {}
                x = l + margins
                for col, w, h in zip(columns, widths, heights):
                    y = t - margins - tick((height - h) * align / 2)
                    for z in col:
                        item = choices[z]
                        left = x + tick((w - item["w"]) / 2)
                        rects[z] = [left, y - item["h"], left + item["w"], y]
                        y -= item["h"] + gap
                    x += w + xgap
                cost = 0
                for link in links.values():
                    pts = []
                    for z, terms in link.items():
                        a, c, f, g = choices[z]["rect"]
                        u, v, U, V = rects[z]
                        pts.extend(
                            [
                                (x + (u + U - a - f) / 2, y + (v + V - c - g - 20) / 2)
                                for x, y, _ in (choices[z]["plan"]["pins"][k] for k in terms)
                            ]
                        )
                    xx, yy = zip(*pts)
                    cost += max(xx) - min(xx) + max(yy) - min(yy)
                candidates.append((cost, rects))
    return sorted(candidates, key=lambda q: q[0])
