"""Extract pin-specific exits from native selected-symbol SVG, independent of schematic wiring."""

import json
from collections import defaultdict
from hashlib import sha256
from xml.etree import ElementTree as ET

from layout import bounds, box, intersects, on, rotate
from orthogonal import move, up


def digest(value):
    return sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def tag(e):
    return e.tag.rsplit("}", 1)[-1]


def extract(svg, c):
    """Accept an explicit unfilled housing containing independent figures.
    Reject unsupported art. Selection exports can accumulate previously selected parts.
    """
    prefix = c["primitiveId"] + "-"
    root = ET.fromstring(svg)
    hits = [
        e
        for e in root.iter()
        if e.get("c_partid") == "part" and any(q.get("id", "").startswith(prefix) for q in e.iter())
    ]
    if len(hits) != 1:
        raise ValueError("missing or ambiguous selected part")
    group = hits[0]

    def local(x, y):
        dx, dy = x - c["x"], -y - c["y"]
        return list(rotate(-dx if c.get("mirror") else dx, dy, -c["rotation"]))

    areas = []
    bars = {}
    outlines = []
    numbered = {p["primitiveId"]: p for p in c["pins"]}
    if len(numbered) != len(c["pins"]):
        raise ValueError("duplicate primitive pin")

    def scan(e):
        kind = tag(e)
        if kind == "text" and e.get("c_partid") == "part_attr":
            return
        if e.get("transform"):
            raise ValueError("nested SVG transform")
        if kind == "g" and e.get("c_partid") == "part_pin":
            if e.get("id") not in numbered:
                raise ValueError("unbound primitive pin")
            p = numbered[e.get("id")]
            paths = [q for q in e if tag(q) == "path" and q.get("class") == "pin-bar"]
            if any(
                q not in paths
                and not (
                    tag(q) == "circle"
                    and not q.get("transform")
                    and float(q.get("r")) <= 1
                    and (float(q.get("cx")), -float(q.get("cy"))) == (p["x"], p["y"])
                )
                for q in e
            ):
                raise ValueError("extra pin art")
            if len(paths) != 1 or paths[0].get("transform"):
                raise ValueError("unsupported pin")
            cmd, x, y, axis, length = paths[0].get("d").split()
            x, y, length = map(float, (x, y, length))
            if cmd != "M" or axis not in ("h", "v") or (x, -y) != (p["x"], p["y"]):
                raise ValueError("pin origin")
            dx, dy = (length, 0) if axis == "h" else (0, length)
            if (dx, -dy) != rotate(-abs(length), 0, p["rotation"]) or not length:
                raise ValueError("pin angle")
            number = p["pinNumber"]
            if number in bars:
                raise ValueError("duplicate pin number")
            bars[number] = [local(x, y), local(x + dx, y + dy)]
            return
        if kind == "g":
            for child in e:
                scan(child)
            return
        if not e.get("id", "").startswith(prefix):
            raise ValueError("foreign figure")
        style = dict(k.split(":", 1) for k in e.get("style", "").split(";") if ":" in k)
        if float(style.get("stroke-width", "1")) > 1:
            raise ValueError("wide stroke")
        if (
            kind == "rect"
            and style.get("fill") == "none"
            and not any(float(e.get(k, 0)) for k in ("rx", "ry"))
        ):
            x, y, w, h = (float(e.get(k)) for k in ("x", "y", "width", "height"))
            outlines.append(list(bounds(local(x, y), local(x + w, y + h))))
        elif kind == "polyline":
            pts = list(map(float, e.get("points").replace(",", " ").split()))
            if len(pts) % 2 or len(pts) < 4:
                raise ValueError("malformed polyline")
            areas.append([local(x, y) for x, y in zip(pts[::2], pts[1::2])])
        else:
            raise ValueError(("unsupported symbol figure", kind))

    scan(group)
    if len(outlines) != 1 or len(areas) < 2 or len(bars) != len(numbered):
        raise ValueError("unproven enclosure")
    a, b, r, t = box(c["bbox"])
    expected = bounds(local(a, -b), local(r, -t))
    if any(abs(i - j) > 0.51 for i, j in zip(expected, outlines[0])):
        raise ValueError("frame mismatch")
    left, bottom, right, top = outlines[0]
    if not all(
        left < x < right and bottom < y < top for line in list(bars.values()) + areas for x, y in line
    ):
        raise ValueError("figure reaches outline")
    result = dict(
        outline=outlines[0],
        figures=areas,
        bars=bars,
        device=c["device"]["uuid"],
        symbol=c["symbol"]["uuid"],
    )
    return dict(result, checksum=digest(result))


def bind_profiles(folder, measured, plan=None):
    """Recreate permissions from the native selection on every plan and preflight."""
    from live import read

    profiles = {}
    if (folder / "enclosures.json").exists():
        profiles = read(folder / "enclosures.json")
        svg = (folder / "enclosures.svg").read_bytes()
        receipt = read(folder / "enclosures-receipt.json")
        raw = read(folder / "measured.json")
        info = receipt["result"]
        if (
            not receipt["ok"]
            or info["scope"] != "selection"
            or info["format"] != "svg"
            or info["bytes"] != len(svg)
            or any(receipt["context"][k] != raw["context"][k] for k in ("projectUuid", "documentUuid"))
        ):
            raise ValueError("wrong enclosure export")
        manifest = read(folder / "artwork.json")
        if manifest["sourceSha256"] != sha256(svg).hexdigest() or manifest["profiles"] != {
            k: v["checksum"] for k, v in profiles.items()
        }:
            raise ValueError("stale artwork manifest")
        seen = set()
        for c in measured["components"]:
            ref = c.get("designator")
            if ref in profiles:
                if ref in seen or extract(svg, c) != profiles[ref]:
                    raise ValueError(("symbol geometry changed", ref))
                seen.add(ref)
                c["enclosure"] = profiles[ref]
        if profiles.keys() != seen:
            raise ValueError("missing enclosed components")
    if plan is not None:
        chosen = [p for p in plan["parts"].values() if "enclosure" in p]
        if len(chosen) != len(profiles) or {p["ref"]: p["enclosure"] for p in chosen} != profiles:
            raise ValueError("unverified enclosure in drawing")
    return profiles


def check_transport(plan, transport, zone=None):
    """Avoid CLI partial writes on documents requiring in-outline routing."""
    if transport is not None:
        return
    if any("enclosure" in p and (zone is None or p["zone"] == zone) for p in plan["parts"].values()):
        raise ValueError(
            "Internal terminal routing requires a matching MCP document with sch_draw. Use --transport mcp, or --finalize for a completed page."
        )


def transform(part, point):
    x, y = point
    flip = part.get("mirror", False)
    dx, dy = rotate(-x if flip else x, y, -part["rotation"] if flip else part["rotation"])
    return part["x"] + dx, part["y"] + dy


def placed(part):
    shape = part["enclosure"]
    if digest({k: v for k, v in shape.items() if k != "checksum"}) != shape["checksum"]:
        raise ValueError("profile checksum")

    def lines(seq):
        return [transform(part, q) for q in seq]

    return ({k: lines(v) for k, v in shape["bars"].items()}, [lines(v) for v in shape["figures"]])


def exits(part, pins, inspection=False):
    """Only outward rays, or perpendicular escapes when the outward direction hits internal ink."""
    bars, figures = placed(part)

    def extent(pts):
        xs, ys = zip(*pts)
        return min(xs), min(ys), max(xs), max(ys)

    bodies = [extent(poly) for poly in figures]
    x, y, X, Y = part["bbox"]
    rect = part["enclosure"]["outline"]
    actual = bounds(transform(part, rect[:2]), transform(part, rect[2:]))
    if any(abs(i - j) > 0.51 for i, j in zip(actual, part["bbox"])) or set(pins) != set(bars):
        raise ValueError("profile and physical symbol differ")
    result = {}
    for k, (tip, base) in bars.items():
        px, py, angle = pins[k]
        if (px, py) != tip or base != move(tip, angle, -(abs(base[0] - px) + abs(base[1] - py))):
            raise ValueError(("terminal geometry", k))
        obstacles = bodies + [bounds(*seg) for q, seg in bars.items() if q != k]
        choices = []
        for delta in (0, 90, -90):
            a = (angle + delta) % 360
            dist = (X - px, Y - py, px - x, py - y)[a // 90]
            end = move((px, py), a, up(dist + 10))
            if any(intersects(bounds(tip, end), area, 1.5) for area in obstacles):
                continue
            choices.append((a, end))
            if not delta and not inspection:
                break
        if not choices:
            raise ValueError(("no clear exit", k))
        result[k] = choices
    return result


def lanes(d):
    result = {}
    for k, v in d.parts.items():
        if "enclosure" not in v:
            continue
        pins = {t.rsplit(".", 1)[1]: pt for t, pt in d.pins.items() if t.rsplit(".", 1)[0] == k}
        for q, paths in exits(v, pins).items():
            result[k + "." + q] = paths[d.variation % len(paths)]
    return result


def verify_access(plan, boxes, lines, nets, roots, physical, actual=None):
    """Certify actual in-box segments against measured rays. No permission derived from planned wire names."""
    from audit import covered

    valid = defaultdict(set)
    inside = set()
    errors = []
    for key, part in plan["parts"].items():
        if "enclosure" not in part:
            continue
        pins = {k.rsplit(".", 1)[1]: v for k, v in plan["pins"].items() if k.rsplit(".", 1)[0] == key}
        try:
            if actual is not None:
                c = next(
                    c
                    for c in actual["components"]
                    if c.get("designator") == part["ref"] and c["componentType"] == "part"
                )
                for kind in ("symbol", "device"):
                    if (c.get(kind) or {}).get("uuid") != part["enclosure"][kind]:
                        raise ValueError("changed " + kind)
                actual_pins = {p["pinNumber"]: (p["x"], p["y"], p["rotation"]) for p in c["pins"]}
                if len(actual_pins) != len(c["pins"]) or actual_pins != {
                    k: tuple(v) for k, v in pins.items()
                }:
                    raise ValueError("changed terminal geometry")
                if any(c[k] != part[k] for k in ["x", "y", "rotation"]) or bool(c.get("mirror")) != bool(
                    part.get("mirror")
                ):
                    raise ValueError("changed pose")
            choices = exits(dict(part, bbox=boxes[key]), pins, inspection=True)
        except (StopIteration, ValueError, KeyError) as exc:
            errors.append(["bad-enclosure", key, str(exc)])
            continue
        for q, paths in choices.items():
            k = key + "." + q
            if k not in nets:
                continue
            pt = tuple(pins[q][:2])
            ok = []
            for a, end in paths:
                # Coverage must reach past the true border, independent of the length of the external stub.
                x, y, X, Y = boxes[key]
                dist = (X - pt[0], Y - pt[1], pt[0] - x, pt[1] - y)[a // 90]
                bound = move(pt, a, dist + 0.1)
                if covered(pt, bound, [s for i, s in enumerate(lines) if roots[i] in physical[k]]):
                    ok.append((a, end))
            if len(ok) != 1:
                errors.append(["invalid-enclosure-exit", k, pt])
                continue
            inside.add(k)
            a, end = ok[0]
            for i, (u, v, *_) in enumerate(lines):
                if roots[i] not in physical[k] or not intersects(bounds(u, v), boxes[key]):
                    continue
                if (u[0] == v[0]) != (a % 180 != 0):
                    continue
                lo, hi = sorted((tuple(u), tuple(v)))
                left, right = sorted((pt, end))
                if not (on(lo, pt, end) or on(hi, pt, end)):
                    continue
                if a in (0, 90) and lo < left or a in (180, 270) and hi > right:
                    continue
                valid[key].add(i)
    return valid, inside, errors
