"""Independent diagram metrics and planning of visible ownership captions."""

from collections import Counter, defaultdict

from audit import contains, edges, islands
from geometry import flag_area, flag_caption, label_area
from layout import bounds, box, intersects, on
from orthogonal import extent, grow, tick


def obstacles(p):
    return (
        [v["bbox"] for v in p["parts"].values()]
        + [flag_caption(v) for v in p["marks"]]
        + [flag_area(v) for v in p["marks"]]
        + [label_area(w) for w in p["wires"] if w["label"]]
        + [box(t["bbox"]) for t in p.get("predicted", [])]
    )


def ensure_names(p):
    """A native Name is required for every named island, even without a boundary port."""
    lines = edges(p)
    for w in p["wires"]:
        if not w["label"]:
            continue
        a, b = w["points"]
        cuts = [bounds(x, y) for x, y, n, _ in lines if n != w["net"]]

        def free(bb):
            return not any(intersects(grow(bb, -0.25), cut) for cut in cuts)

        if (
            free(label_area(w))
            or sum(on(b, x, y) for x, y, *_ in lines) != 1
            or any(tuple(b) == tuple(q[:2]) for q in p["pins"].values())
        ):
            continue
        for delta in range(5, int(abs(b[0] - a[0]) + abs(b[1] - a[1])) - 9, 5):
            tip = [v - delta * ((v > u) - (v < u)) for u, v in zip(a, b)]
            if free(label_area(dict(w, points=[a, tip]))):
                w["points"] = [a, tip]
                break
    lines = edges(p)
    ids, _ = islands(lines)
    marked = {i for i, w in zip(ids, p["wires"]) if w["label"]}
    for m in p["marks"]:
        marked.update(
            i for i, (a, b, n, _) in zip(ids, lines) if n == m["net"] and on((m["x"], m["y"]), a, b)
        )
    groups = defaultdict(list)
    for i, w in zip(ids, p["wires"]):
        if i not in marked and not w["net"].startswith("$"):
            groups[i].append(w)
    for wires in sorted(groups.values(), key=lambda ws: -len(ws[0]["net"])):
        net = wires[0]["net"]
        fixed = obstacles(p)
        cuts = [bounds(a, b) for a, b, n, _ in edges(p) if n != net]

        def legal(t):
            rect = label_area(t)
            return not any(intersects(rect, b, 0.4) for b in fixed) and not any(
                intersects(grow(rect, -0.3), b) for b in cuts
            )

        valid = [w for w in wires if legal(w)]

        def pref(w):
            (x, y), (u, v) = w["points"]
            return (x == u, -abs(x - u) - abs(y - v))

        if valid:
            min(valid, key=pref)["label"] = True
            continue
        # A free horizontal or vertical tap. Never add a junction at an X.
        options = []
        for w in wires:
            a, b = w["points"]
            for start in (tuple(a), tuple(b), (tick((a[0] + b[0]) / 2), tick((a[1] + b[1]) / 2))):
                if not on(start, a, b):
                    continue
                for dx, dy in ((1, 0), (0, 1), (-1, 0), (0, -1)):
                    for length in (10, 25, 50, 85, 120, 160):
                        dest = start[0] + dx * length, start[1] + dy * length
                        t = dict(w, points=[start, dest], label=True)
                        bb = bounds(start, dest)
                        if any(intersects(bb, area, 0.2) for area in cuts + fixed):
                            break
                        if any(
                            on(pt[:2], start, dest) and tuple(pt[:2]) != start for pt in p["pins"].values()
                        ):
                            break
                        if legal(t):
                            options.append((length, t))
                            break
        if not options:
            raise ValueError(("no visible Name", net))
        p["wires"].append(min(options, key=lambda v: v[0])[1])


def place_notes(p, spec, rect):
    fixed = obstacles(p) + [grow(bounds(a, b), 0.7) for a, b, *_ in edges(p)]
    fixed += [grow([x, y, x, y], 2) for x, y, _ in p["pins"].values()]
    p["notes"] = []
    for r, t in spec["intent"].get("inferred", {}).items():
        if r not in p["parts"]:
            continue
        part = p["parts"][r]
        x, y = part["x"], part["y"]
        text = r + " 推测归属"
        w = 5 * len(r) + 34
        best = None
        for radius in range(10, 151, 5):
            for a in range(-radius, radius + 1, 5):
                b = radius - abs(a)
                for delta in (-b, b) if b else (0,):
                    l = tick(x + a - w / 2)
                    v = y + delta
                    area = [l, v - 5, l + w, v + 5]
                    extra = 0 if contains(rect, area) else 25
                    key = (radius + extra, abs(a), l, v)
                    if best and best[0] <= key:
                        continue
                    if not any(intersects(area, obs, 1) for obs in fixed):
                        best = key, area
            if best and radius >= best[0][0]:
                break
        if best is None:
            raise ValueError(("no space for ownership note", r))
        area = best[1]
        fixed.append(area)
        p["notes"].append(dict(zone=part["zone"], ref=r, owner=t["owner"], text=text, rect=area))
    return extent([rect] + [n["rect"] for n in p["notes"]])


def check_notes(p, spec):
    errors = []
    warnings = []
    fixed = obstacles(p) + [bounds(a, b) for a, b, *_ in edges(p)]
    notes = p.get("notes", [])
    expected = spec["intent"].get("inferred", {})
    if Counter(v["ref"] for v in notes) != Counter(expected.keys()):
        errors.append(["note-inventory"])
    for v in notes:
        area = v["rect"]
        r = v["ref"]
        z = v["zone"]
        a, b, x, y = p["frames"][z]["rect"]
        if (
            v["owner"] != expected.get(r, {}).get("owner")
            or v["text"] != r + " 推测归属"
            or p["parts"][r]["zone"] != z
            or not contains([a, b, x, y - 18], area)
            or any(intersects(area, q) for q in fixed)
        ):
            errors.append(["note-collision-or-mismatch", r, area])
        fixed.append(area)
        warnings.append(["推测归属", r, v["owner"]])
    return errors, warnings


def path_metrics(spec, p, intent):
    from layout import topology

    ns = topology(spec)
    lines = edges(p)
    ids, xx = islands(lines)
    labels = defaultdict(set)
    for i, (_, _, n, z) in zip(ids, lines):
        labels[z, n].add(i)
    splits = [dict(zone=z, net=n, count=len(rows)) for (z, n), rows in labels.items() if len(rows) > 1]
    crossings = []
    for i, j in xx:
        (a, b, n, z), (c, _d, m, _) = lines[i], lines[j]
        x, y = (a[0], c[1]) if a[0] == b[0] else (c[0], a[1])
        crossings.append(dict(point=[x, y], nets=[n, m], zone=z))
    main = []
    feedback = []
    reversals = 0
    for z, pol in intent["zones"].items():
        roles = spec["intent"]["roles"][z]

        def pins(r):
            if r in roles:
                return [q for q in ns if q.split(".")[0] == roles[r]]
            a, _, b = r.partition(".")
            return [roles[a] + "." + b] if a in roles else []

        def add(items, n):
            if n and n not in items:
                items.append(n)

        for loop in pol.get("loops", []):
            nets = []
            for k in ("sense", "output"):
                for q in pins(loop[k]):
                    add(nets, ns.get(q))
            for r in loop.get("via", []):
                for q in pins(r):
                    add(nets, ns.get(q))
            feedback.append(dict(zone=z, core=loop["output"], nets=nets))
        for stage in pol.get("stages", []):
            if stage.get("kind") == "inverting":
                for r in (
                    stage.get("inputs", []) + sum(stage.get("legs", []), []) + stage.get("branches", [])
                ):
                    for q in pins(r):
                        add(main, ns.get(q))
        for arc in pol.get("paths", []):
            if len(arc) > 2 and "." in arc[0] and "." in arc[-1]:
                nets = []
                for r in arc:
                    for q in pins(r):
                        add(nets, ns.get(q))
                feedback.append(dict(zone=z, core=arc[-1] + " → " + arc[0], nets=nets))
        for chain in pol.get("paths", []) + [pol.get("mainPath", [])]:
            for a, b in zip(chain, chain[1:]):
                if a in spec["intent"]["rails"]:
                    add(main, a)
                if b in spec["intent"]["rails"]:
                    add(main, b)
                for q in pins(a):
                    if ns.get(q) in {ns.get(v) for v in pins(b)}:
                        add(main, ns.get(q))
        if pol.get("feedback"):
            fb = pol["feedback"]
            feedback.append(
                dict(zone=z, core=fb["sense"], nets=[ns[pins(fb["sense"])[0]], pol["mainPath"][-1]])
            )
        for loop in pol.get("loops", []):
            add(main, ns[pins(loop["output"])[0]])
        stages = [s["core"] for s in pol.get("stages", []) if s.get("core")]
        for a, b in zip(stages, stages[1:]):
            reversals += int(p["parts"][roles[b]]["x"] < p["parts"][roles[a]]["x"])
    for n in spec["intent"].get("endpoints", []):
        add(main, n)
    density = Counter()
    parallel = 0
    for a, b, _, _ in lines:
        for x in range(int(min(a[0], b[0]) // 80), int(max(a[0], b[0]) // 80) + 1):
            for y in range(int(min(a[1], b[1]) // 80), int(max(a[1], b[1]) // 80) + 1):
                density[x, y] += 1
    from audit import neighbours

    for i, j in neighbours([line[:2] for line in lines]):
        a, b, n, _ = lines[i]
        u, v, m, _ = lines[j]
        if n == m:
            continue
        for k in (0, 1):
            if a[k] == b[k] and u[k] == v[k] and abs(a[k] - u[k]) <= 10:
                a1, b1 = sorted((a[1 - k], b[1 - k]))
                a2, b2 = sorted((u[1 - k], v[1 - k]))
                parallel += max(0, min(b1, b2) - max(a1, a2) - 80)
    exemptions = {(z, n) for z, n, _ in p["exceptions"]}
    avoided = sum(r["count"] - 1 for r in splits if (r["zone"], r["net"]) not in exemptions)
    return dict(
        main=main,
        feedback=feedback,
        crossings=crossings,
        split=splits,
        extraIslands=avoided,
        reversals=reversals,
        parallelExcess=parallel,
        peakDensity=max(density.values(), default=0),
    )


def corridor(spec, p, z, n, a, b):
    """A short join is permitted only between open neighboring groups on a declared interface."""
    agent = spec["intent"].get("agentLayout", {})
    if p["frames"][z].get("outline", True):
        return False
    bb = bounds(a, b)
    if not contains(spec["intent"]["sheet"], bb) or any(
        intersects(bb, k) for k in spec["intent"]["keepouts"]
    ):
        return False
    touched = [k for k, f in p["frames"].items() if intersects(bb, f["rect"])]
    if z not in touched or len(touched) != 2 or any(p["frames"][k].get("outline", True) for k in touched):
        return False
    if "sections" in agent:
        if not any(link["net"] == n and set(link["zones"]) == set(touched) for link in agent["links"]):
            return False
    elif n not in spec["intent"].get("interfaces", []):
        return False
    if not any(
        tuple(w["points"][0]) == tuple(a) and tuple(w["points"][-1]) == tuple(b) and w.get("interzone")
        and w["net"] == n and w["zone"] == z
        for w in p["wires"]
    ):
        return False
    return any(contains(p["frames"][k]["rect"], [*b, *b]) for k in touched if k != z) and contains(
        p["frames"][z]["rect"], [*a, *a]
    )


def join_interfaces(spec, p):
    """Compare retained names and unobstructed short orthogonal routes at free tips."""
    from itertools import combinations

    options = []
    fixed = obstacles(p) + [v["rect"] for v in p.get("notes", [])]
    for f in p["frames"].values():
        x, y, X, Y = f["rect"]
        fixed.append([x, Y - 20, X, Y])
    for u, v in combinations(
        [w for w in p["wires"] if w["label"] and not p["frames"][w["zone"]].get("outline", True)], 2
    ):
        z, n = u["zone"], u["net"]
        k = v["zone"]
        if (
            n != v["net"]
            or k == z
            or n not in spec["intent"]["interfaces"]
            or not u["label"]
            or not v["label"]
        ):
            continue
        a, b = tuple(u["points"][-1]), tuple(v["points"][-1])
        distance = abs(b[0] - a[0]) + abs(b[1] - a[1])
        reason = "too far"
        if 0 < distance <= 180:
            reason = "no clear corridor"
            for tip in [a, b]:
                if sum(on(tip, c, d) for c, d, *_ in edges(p)) != 1:
                    break
            else:
                for corner in [a, (b[0], a[1]), (a[0], b[1])]:
                    pts = [a] + ([corner] if corner not in (a, b) else []) + [b]
                    new = []
                    for r, s in zip(pts, pts[1:]):
                        if r[0] != s[0] and r[1] != s[1]:
                            break
                        bb = bounds(r, s)
                        if any(intersects(bb, area, 1) for area in fixed if area != label_area(v)):
                            break
                        if any(on(t[:2], r, s) for t in p["pins"].values()):
                            break
                        if any(
                            intersects(bb, bounds(c, d))
                            for c, d, *_ in edges(p)
                            if (tuple(c), tuple(d))
                            not in [(tuple(u["points"][0]), a), (tuple(v["points"][0]), b)]
                        ):
                            break
                        if any(on(t["points"][0], r, s) for t in [u, v]):
                            break
                        target = next((q for q in (z, k) if contains(p["frames"][q]["rect"], bb)), z)
                        new.append(dict(net=n, zone=target, label=False, points=[r, s], interzone=True))
                    if len(new) != len(pts) - 1:
                        continue
                    trial = dict(p, wires=p["wires"] + new)
                    if not all(
                        contains(p["frames"][w["zone"]]["rect"], bounds(*w["points"]))
                        or corridor(spec, trial, w["zone"], n, *w["points"])
                        for w in new
                    ):
                        continue
                    v["label"] = False
                    p["wires"].extend(new)
                    reason = "joined"
                    break
        options.append(dict(net=n, zones=[z, k], distance=distance, decision=reason))
    return options
