"""Keep electrical partitions, drawn lines and displayed names independent."""

from collections import defaultdict
from itertools import combinations

from layout import bounds, box, intersects, on, rotate, segments, topology


def edges(plan):
    return [(a, b, w["net"], w["zone"]) for w in plan["wires"] for a, b in segments(w)]


def compact(plan):
    # Merge overlapping runs, never turn an X into a junction by splitting there.
    runs = defaultdict(list)
    named = []
    for w in plan["wires"]:
        for a, b in segments(w):
            if a == b or (a[0] != b[0] and a[1] != b[1]):
                raise ValueError(w)
            if w["label"]:
                named.append(dict(w, points=[a, b]))
                continue
            v = int(a[0] == b[0])
            runs[w["zone"], w["net"], v, a[1 - v]].append(sorted((a[v], b[v])))
    result = []
    for (zone, net, v, level), intervals in runs.items():
        spans = []
        for lo, hi in sorted(intervals):
            # Keep vertical endpoints when two collinear pieces abut. A
            # horizontal through-run then forms a genuine tee, not a floating X.
            if spans and (spans[-1][1] > lo or (not v and spans[-1][1] == lo)):
                spans[-1][1] = max(spans[-1][1], hi)
            else:
                spans.append([lo, hi])
        for span in spans:
            result.append(
                {
                    "zone": zone,
                    "net": net,
                    "points": [(level, a) if v else (a, level) for a in span],
                    "label": False,
                }
            )
    # A tee can become a floating X when two horizontal arms get merged
    # across a vertical through-run. Split only at witnessed same-net joints.
    endpoints = {(w["zone"], w["net"], tuple(q)) for w in plan["wires"] for q in w["points"]}
    cuts = defaultdict(set)
    lines = [w["points"] for w in result]
    for i, j in neighbours(lines):
        a, b = lines[i]
        c, d = lines[j]
        if (a[0] == b[0]) == (c[0] == d[0]):
            continue
        if a[0] == b[0]:
            a, b, c, d, i, j = c, d, a, b, j, i
        u, v = result[i], result[j]
        if (u["zone"], u["net"]) != (v["zone"], v["net"]):
            continue
        q = (c[0], a[1])
        if a[0] < q[0] < b[0] and c[1] < q[1] < d[1] and (u["zone"], u["net"], q) in endpoints:
            cuts[j].add(q)
    if cuts:
        out = []
        for i, w in enumerate(result):
            a, b = w["points"]
            pts = [a, *sorted(cuts[i]), b]
            out.extend(dict(w, points=[x, y]) for x, y in zip(pts, pts[1:]))
        result = out
    # Place all continuous horizontal runs before abutting vertical halves.
    # Otherwise the host merges the halves before it sees the crossing.
    result.sort(key=lambda w: w["points"][0][0] == w["points"][1][0])
    return dict(plan, wires=result + named)


def contains(rect, b):
    return rect[0] <= b[0] and rect[1] <= b[1] and rect[2] >= b[2] and rect[3] >= b[3]


def islands(lines):
    """Re-use geometry within a search, discarding net names without coalescing their owners."""
    parents, crosses = _islands(tuple((tuple(a), tuple(b)) for a, b, *_ in lines))
    return list(parents), list(crosses)


from functools import lru_cache


def neighbours(lines):
    buckets = defaultdict(list)
    for j, (a, b) in enumerate(lines):
        x, y, X, Y = bounds(a, b)
        indices = set()
        for u in range(int(x // 80), int(X // 80) + 1):
            for v in range(int(y // 80), int(Y // 80) + 1):
                ids = buckets[u, v]
                indices.update(ids)
                ids.append(j)
        for i in indices:
            yield i, j


@lru_cache(maxsize=128)
def _islands(lines):
    """Union only endpoint contact (includes T and overlap). Interior X stays open."""
    parents = list(range(len(lines)))

    def find(i):
        while i != parents[i]:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i

    crosses = []
    for i, j in sorted(neighbours(lines)):
        a, b = lines[i][:2]
        c, d = lines[j][:2]
        if any([on(a, c, d), on(b, c, d), on(c, a, b), on(d, a, b)]):
            parents[find(i)] = find(j)
        elif intersects(bounds(a, b), bounds(c, d)):
            crosses.append((i, j))
    return tuple(find(i) for i in range(len(lines))), tuple(crosses)


def covered(a, b, lines):
    v = int(a[0] == b[0])
    lo, hi = sorted((a[v], b[v]))
    for x, y in sorted(sorted((c[v], d[v])) for c, d, *_ in lines if c[1 - v] == d[1 - v] == a[1 - v]):
        if x <= lo:
            lo = max(lo, y)
    return lo >= hi


def native_lines(data):
    return [
        ((w["x0"], w["y0"]), (w["x1"], w["y1"]), w["net"], w["primitiveId"])
        for w in data["wires"]
        if (w["x0"], w["y0"]) != (w["x1"], w["y1"])
    ]


def scene(data):
    lines = native_lines(data)
    roots, _crosses = islands(lines)
    names = defaultdict(list)
    for a in data["pagePrimitives"]["attributes"]:
        if a["Key"] == "Name" and a["ValueVisible"] and a["Value"]:
            names[a["ParentPrimitiveId"]].append([a["Value"], a["X"], a["Y"]])
    groups = defaultdict(lambda: {"wires": [], "pins": [], "markers": [], "labels": [], "nets": []})
    for r, (a, b, n, w) in zip(roots, lines):
        g = groups[r]
        g["wires"].append([w, a, b, n])
        for t in names[w]:
            if t not in g["labels"]:
                g["labels"].append(t)
    for c in data["components"]:
        kind = c["componentType"]
        if kind == "sheet":
            continue
        for p in c["pins"]:
            point = (p["x"], p["y"])
            for r in {r for r, (a, b, *_) in zip(roots, lines) if on(point, a, b)}:
                g = groups[r]
                if kind in ("part", "block_symbol"):
                    g["pins"].append(c["designator"] + "." + p["pinNumber"])
                    if p["net"] and p["net"] not in g["nets"]:
                        g["nets"].append(p["net"])
                else:
                    g["markers"].append([kind, c.get("net"), *point, c["primitiveId"]])
    return list(groups.values())


def review(spec, p, data=None, texts=None):
    actual = data is not None
    errors = []
    warnings = []

    def err(code, *details):
        errors.append([code, *details])

    nets = topology(spec)
    ir = spec["connectivity"]
    nc = {
        c["id"] + "." + a["number"]: bool(a.get("noConnected")) for c in ir["components"] for a in c["pins"]
    }
    world = {k: tuple(v[:2]) for k, v in p["pins"].items()}
    refs = {v["ref"]: k for k, v in p["parts"].items()}
    boxes = {k: v["bbox"] for k, v in p["parts"].items()}
    marks = p["marks"]
    predicted = edges(p)
    lines = predicted
    labels = [(w["net"], w["points"][0]) for w in p["wires"] if w["label"]]
    if (
        set(world) != set(nc)
        or set(nets) - set(world)
        or len(nc) != sum(len(c["pins"]) for c in ir["components"])
    ):
        err("pin-inventory")
    for c in ir["components"]:
        for a in c["pins"]:
            k = c["id"] + "." + a["number"]
            if sum((k in nets, nc[k], a.get("connectionState") == "unconnected")) != 1:
                err("ambiguous-pin-state", k)
    assigned = dict(p.get("pinOwners", {}))
    for key, pin in spec["intent"].get("pinOwners", {}).items():
        if assigned.setdefault(key, pin) != pin:
            err("owner-conflict", key, pin, assigned[key])
    for peripheral, owner in assigned.items():
        if owner not in nets:
            err("owner-pin", owner)
        elif not any(k.startswith(peripheral + ".") and n == nets[owner] for k, n in nets.items()):
            err("owner-net", owner, peripheral)
    if actual:
        lines = native_lines(data)
        if not data.get("pinNetsAvailable") or not data.get("wiresAvailable"):
            err("missing-evidence")
        pins = {}
        marks = []
        labels = []
        anon = defaultdict(set)
        expected = defaultdict(set)
        for c in data["components"]:
            if c["componentType"] in ("netflag", "netport", "netlabel"):
                marks.append({"net": c["net"], "x": c["x"], "y": c["y"], "rotation": c["rotation"]})
            if c["componentType"] != "part":
                continue
            ref = refs.get(c["designator"])
            if ref is None:
                err("unknown-part", c["designator"])
                continue
            boxes[ref] = box(c["bbox"])
            for t in c["pins"]:
                key = ref + "." + t["pinNumber"]
                if key in pins:
                    err("duplicate-pin", key)
                pins[key] = (t["x"], t["y"])
                if world.get(key) != pins[key]:
                    err("pin-moved", key, pins[key])
                if t.get("netAmbiguous") or t.get("netUnresolved") or t["net"] is None:
                    err("unknown-net", key)
                if nc.get(key) != t["noConnected"]:
                    err("nc", key)
                n = nets.get(key)
                if not n:
                    if t["net"]:
                        err("unexpected-net", key, t["net"])
                else:
                    expected[n].add(key)
                    if not t["net"]:
                        err("empty-net", key)
                    anon[t["net"]].add(key)
                    if n in spec["intent"]["rails"] + spec["intent"]["signals"] and n != t["net"]:
                        err("named-net", key, n, t["net"])
        if set(pins) != set(world):
            err("actual-inventory")
        world = pins
        for n, group in expected.items():
            if group not in anon.values():
                err("partition", n, sorted(group))
        for a, b, *_ in predicted:
            if not covered(a, b, lines):
                err("missing-wire", a, b)
        for a, b, *_ in lines:
            if not covered(a, b, predicted):
                err("extra-wire", a, b)
        for g in scene(data):
            for name, x, y in g["labels"]:
                labels.append((name, (x, y)))

        def stamp(m):
            return m["net"], m["x"], m["y"], m["rotation"]

        if sorted(map(stamp, marks)) != sorted(map(stamp, p["marks"])):
            err("markers", list(map(stamp, marks)))
    roots, xx = islands(lines)
    owners = defaultdict(set)
    physical = defaultdict(set)
    marked = defaultdict(list)

    def find(pt):
        return {r for r, (a, b, *_) in zip(roots, lines) if on(pt, a, b)}

    for key, pt in world.items():
        found = find(pt)
        if key in nets:
            if len(found) != 1:
                err("not-attached", key, pt)
            for r in found:
                owners[r].add(nets[key])
                physical[key].add(r)

        elif found:
            err("wire-on-open", key, pt)
    allowed = defaultdict(set)
    internal = set()
    if any("enclosure" in part for part in p["parts"].values()):
        from enclosure import verify_access

        allowed, internal, problems = verify_access(p, boxes, lines, nets, roots, physical, data)
        errors.extend(problems)
    for key, pt in world.items():
        if key in nets and key not in internal and physical[key]:
            dx, dy = rotate(1, 0, p["pins"][key][2])
            if not covered(pt, (pt[0] + dx, pt[1] + dy), lines):
                err("pin-direction", key, pt)
            for a, b, *_ in lines:
                if a == pt:
                    vx, vy = b[0] - pt[0], b[1] - pt[1]
                elif b == pt:
                    vx, vy = a[0] - pt[0], a[1] - pt[1]
                else:
                    continue
                if vx * dx + vy * dy <= 0 or vx * dy - vy * dx != 0:
                    err("pin-exit-direction", key, a, b)
    for key, bb in boxes.items():
        zone = p["parts"][key]["zone"]
        if not contains(p["frames"][zone]["rect"], bb):
            err("outside-zone", key)
    for a, b in combinations(boxes, 2):
        if intersects(boxes[a], boxes[b]):
            err("overlap", a, b)
    for z, f in p["frames"].items():
        if not contains(spec["intent"]["sheet"], f["rect"]) or any(
            intersects(f["rect"], k) for k in spec["intent"]["keepouts"]
        ):
            err("frame", z)
    for z, t in combinations(p["frames"], 2):
        if intersects(p["frames"][z]["rect"], p["frames"][t]["rect"]):
            err("zone-overlap", z, t)
    for i, (a, b, n, z) in enumerate(lines):
        bb = bounds(a, b)
        if a == b or (a[0] != b[0] and a[1] != b[1]):
            err("non-orthogonal", a, b)
        if not actual:
            owners[roots[i]].add(n)
            if not contains(p["frames"][z]["rect"], bb):
                from readability import corridor

                if not corridor(spec, p, z, n, a, b):
                    err("wire-outside", n, a, b)
        for key, body in boxes.items():
            if intersects(bb, body) and i not in allowed[key]:
                err("through-body", key, a, b)
    pin_points = set(world.values())
    for m in marks:
        pt = m["x"], m["y"]
        if pt in pin_points:
            err("marker-on-pin", m["net"], pt)
        found = find(pt)
        if len(found) != 1:
            err("marker-not-attached", pt)
        for r in found:
            owners[r].add(m["net"])
            marked[r].append(m["net"])
    if actual:
        for g in scene(data):
            a, b = g["wires"][0][1:3]
            for r in find(a):
                for t in g["labels"]:
                    marked[r].append(t[0])
                    owners[r].add(t[0])
    else:
        for n, pt in labels:
            for r in find(pt):
                marked[r].append(n)
    for r in set(roots):
        if len(owners[r]) != 1:
            err("bridge-or-unknown", lines[r][:2], sorted(owners[r]))
        if len(marked[r]) > 1:
            err("redundant-marker", lines[r][:2], marked[r])
    for peripheral, owner in assigned.items():
        if not any(physical[owner] & physical[k] for k in nets if k.startswith(peripheral + ".")):
            err("detached-peripheral", peripheral, owner)
    for pins in p["groups"]:
        if not set.intersection(*(physical[k] for k in pins)):
            err("split-required", pins)
    explicit = spec["intent"].get("connectionIntent")
    if explicit is not None:
        from connection_intent import local_failures

        errors.extend(local_failures(spec, physical))
        for port in explicit["ports"]:
            expected_kind = "net_port_" + port["direction"]
            if not any(m["net"] == port["net"]
                       and (actual or m.get("kind") == expected_kind)
                       and physical[port["pin"]] & find((m["x"], m["y"]))
                       for m in marks):
                err("intent-port-missing", port["id"], port["pin"], expected_kind)
    zones = defaultdict(set)
    for k, n in nets.items():
        zones[p["parts"][k.rsplit(".", 1)[0]]["zone"], n].update(physical[k])
    strict_glyphs = set(spec["intent"].get("strictRailGlyphZones", ()))
    if strict_glyphs and not actual:
        from visual import mark_readability

        errors.extend(mark_readability(p, glyph_zones=strict_glyphs)["errors"])
    exceptions = {(z, n) for z, n, reason in p["exceptions"] if reason.strip()}
    for (z, n), ids in zones.items():
        if len(ids) > 1:
            if (z, n) not in exceptions:
                err("split-local", z, n, len(ids))
            else:
                warnings.append(["local-exception", z, n, len(ids)])
        if any(t not in marked or not marked[t] for t in ids) and (
            len(ids) > 1 or len([1 for dz, dn in zones if dn == n]) > 1
        ):
            err("boundary-missing", z, n)
    # visible_text.bboxes excludes native names attached to wire primitives.
    # Keep heuristic extents separate from measured text and visual sign-off.
    if actual:
        wire_ids = {w["primitiveId"] for w in data["wires"]}
        names = [
            (a["Value"], a["X"], a["Y"], a["Rotation"] or 0)
            for a in data["pagePrimitives"]["attributes"]
            if a["ParentPrimitiveId"] in wire_ids
            and a["Key"] == "Name"
            and a["ValueVisible"]
            and a["Value"]
        ]
    else:
        names = []
        for w in p["wires"]:
            if not w["label"]:
                continue
            a, b = w["points"][0], w["points"][-1]
            names.append((w["net"], (a[0] + b[0]) / 2, (a[1] + b[1]) / 2, 90 if a[0] == b[0] else 0))
    labelboxes = {}
    for idx, (n, x, y, angle) in enumerate(names):
        if x is None or y is None:
            err("unlocated-label", n)
            continue
        width = sum(8 if ord(c) > 255 else 4.4 for c in n)
        dx, dy = rotate(width, 7, angle)
        area = bounds((x, y), (x + dx, y + dy))
        if not any(contains(f["rect"], area) for f in p["frames"].values()):
            err("label-outside", n, area)
        labelboxes["wire." + str(idx) + "." + n] = area
    for m in marks:
        pt = m["x"], m["y"]
        if not any(contains(f["rect"], (*pt, *pt)) for f in p["frames"].values()):
            err("flag-outside", pt)
    if actual:
        for item in data["components"]:
            if item["componentType"] not in ("netflag", "netport") or not item.get("bbox"):
                continue
            bb = box(item["bbox"])
            if not any(contains(f["rect"], bb) for f in p["frames"].values()):
                err("flag-body-outside", item["net"], bb)
            for k, b in boxes.items():
                if intersects(b, bb):
                    err("flag-body-contact", k, bb)
    for name, b in labelboxes.items():
        for k, t in boxes.items():
            if intersects(b, t):
                err("label-body", name, k)
    if texts or labelboxes:
        texts = texts or {"items": []}
        visible = dict(labelboxes)
        for v in texts["items"]:
            if v.get("componentType") == "sheet":
                continue
            b = box(v["bbox"])
            if b == (0, 0, 0, 0):
                continue
            name = str(v.get("designator") or v["id"]) + "." + str(v.get("key"))
            if name in visible:
                name += "#" + str(v["id"])
            visible[name] = b
            if not any(contains(f["rect"], b) for f in p["frames"].values()):
                err("text-outside", name, b)
            for k, t in boxes.items():
                if intersects(b, t, -0.6):
                    err("text-body", name, k, b)
            for a, c, *_ in lines:
                if intersects((b[0] + 0.5, b[1] + 0.5, b[2] - 0.5, b[3] - 0.5), bounds(a, c)):
                    err("text-wire", name, b, a, c)
        for a, b in combinations(visible, 2):
            if intersects(visible[a], visible[b], -0.5):
                err("text-overlap", a, b, visible[a], visible[b])
        if texts.get("unmeasured"):
            err("incomplete-text", texts["unmeasured"])
        if texts.get("unmeasured"):
            warnings.append(["unmeasured", texts["unmeasured"]])
    length = sum(abs(a[0] - b[0]) + abs(a[1] - b[1]) for a, b, *_ in lines)
    return {
        "locations": [locate(p, issue) for issue in errors],
        "errors": errors,
        "warnings": warnings,
        "crossings": [(lines[i][:2], lines[j][:2]) for i, j in xx],
        "islands": len(set(roots)),
        "length": length,
        "pins": len(world),
        "nc": sum(nc.values()),
        "labels": labels,
        "marked": len(marks),
    }


def locate(plan, issue):
    """Bounding region for inspection. Global inventory failures have no location."""
    areas, ids, zones = [], set(), set()
    by_ref = {v["ref"]: k for k, v in plan["parts"].items()}

    def visit(item):
        if isinstance(item, str):
            head = item.rsplit(".", 1)[0]
            key = head if head in plan["parts"] else by_ref.get(head)
            if key is not None:
                ids.add(key)
                areas.append(plan["parts"][key]["bbox"])
                zones.add(plan["parts"][key]["zone"])
            if item in plan["frames"]:
                zones.add(item)
        elif isinstance(item, (tuple, list)):
            if len(item) in (2, 4) and all(isinstance(x, (float, int)) for x in item):
                areas.append(tuple(item) if len(item) == 4 else tuple(item) * 2)
            else:
                for x in item:
                    visit(x)

    for entry in issue[1:]:
        visit(entry)
    if not areas:
        areas.extend(plan["frames"][z]["rect"] for z in zones)
    region = None
    if areas:
        region = [
            min(a[0] for a in areas),
            min(a[1] for a in areas),
            max(a[2] for a in areas),
            max(a[3] for a in areas),
        ]
        for z, frame in plan["frames"].items():
            if intersects(region, frame["rect"]):
                zones.add(z)
    return {"code": issue[0], "parts": sorted(ids), "zones": sorted(zones), "bbox": region}


def missing(a, b, seen):
    """Only expose uncovered intervals. A replay of an overlapping wire can change topology."""
    i = int(a[0] == b[0])
    lo, hi = sorted([a[i], b[i]])

    def point(x):
        return [a[0], x] if i else [x, a[1]]

    for l, h in sorted(sorted([c[i], d[i]]) for c, d, *_ in seen if c[1 - i] == d[1 - i] == a[1 - i]):
        if h <= lo or l >= hi:
            continue
        if l > lo:
            yield [point(lo), point(l)]
        lo = max(lo, h)
    if lo < hi:
        yield [point(lo), point(hi)]


def merge_local_ports(plan, texts=None, only=None, reach=120):
    """Join short, clear, same-zone signal stubs. Preserve one native name per island.

    Only use terminal tips, never the middle of a wire. Exclusions and intentional
    split supplies are left to the role-level bank/decoupling routines.
    """
    result = dict(plan, wires=[dict(w) for w in plan["wires"]])
    decisions = []
    excepted = {(z, n) for z, n, why in plan["exceptions"] if why}
    obstacles = [(ref, t["bbox"]) for ref, t in plan["parts"].items()]
    obstacles.extend((v["id"], box(v["bbox"])) for v in (texts or {}).get("items", []) if v.get("bbox"))
    obstacles.extend(
        (m["net"], (m["x"] - 10, m["y"] - 10, m["x"] + 10, m["y"] + 10)) for m in plan["marks"]
    )
    while True:
        stubs = [w for w in result["wires"] if w["label"] and (not only or only == w["zone"])]
        changed = False
        for a, b in combinations(stubs, 2):
            zone, n = a["zone"], a["net"]
            if (zone, n) != (b["zone"], b["net"]) or (zone, n) in excepted:
                continue
            x, y = map(tuple, a["points"])
            u, v = map(tuple, b["points"])
            distance = abs(y[0] - v[0]) + abs(y[1] - v[1])
            entry = {"zone": zone, "net": n, "tips": [y, v]}
            if distance > reach:
                decisions.append(dict(entry, blocked="distance"))
                continue
            lines = edges(result)
            parents, _ = islands(lines)

            def at(q, parents=parents, lines=lines):
                return {r for r, (p, t, *_) in zip(parents, lines) if on(q, p, t)}

            if at(x) & at(u):
                b["label"] = False
                decisions.append(dict(entry, merged="already wired"))
                changed = True
                break
            # Refuse internal tips and folded leads. The far end must be free.
            if any(sum(on(q, p, t) for p, t, *_ in lines) != 1 for q in (y, v)):
                decisions.append(dict(entry, blocked="branch at tip"))
                continue
            reason = "backtracking"
            for corner in ((y[0], v[1]), (v[0], y[1])):
                route = [(p, t) for p, t in ((y, corner), (corner, v)) if p != t]
                if not route:
                    continue
                if on(x, *route[0]) or on(u, *route[-1]):
                    continue
                stop = None
                for p, t in route:
                    rect = bounds(p, t)
                    if not contains(result["frames"][zone]["rect"], rect):
                        stop = "frame"
                    for owner, area in obstacles:
                        if intersects(rect, area, 2):
                            stop = owner
                            break
                    for k, pt in result["pins"].items():
                        if on(pt[:2], p, t):
                            stop = k
                            break
                    for l, r, net, _ in lines:
                        if not intersects(rect, bounds(l, r)):
                            continue
                        if net == n and (l, r) in [(x, y), (u, v)]:
                            if bounds(l, r) == rect or any(on(q, l, r) and q not in (y, v) for q in (p, t)):
                                stop = "overlap"
                        else:
                            stop = net
                    if stop:
                        break
                if stop:
                    reason = stop
                    continue
                b["label"] = False
                result["wires"].extend(
                    {"zone": zone, "net": n, "points": [p, t], "label": False} for p, t in route
                )
                decisions.append(dict(entry, merged=route))
                changed = True
                break
            if changed:
                break
            decisions.append(dict(entry, blocked=reason))
        if not changed:
            break
    result["portDecisions"] = decisions
    return result
