"""Normalize native symbol information. The staging grid is never a planning input."""

from math import ceil

from audit import edges
from layout import bounds, box, intersects, rotate, unplace, unplace_angle
from orthogonal import extent, grow, move, tick, up


MARK_TEXT_CLEARANCE = 5  # One native schematic grid step.


def shape(symbol, angle):

    def trans(x, y):
        return rotate(*unplace(symbol, x, y), angle)

    b = box(symbol["bbox"])
    pins = {
        q["pinNumber"]: (*trans(q["x"], q["y"]), (unplace_angle(symbol, q["rotation"]) + angle) % 360)
        for q in symbol["pins"]
    }
    return tuple(round(v, 6) for v in bounds(trans(*b[:2]), trans(*b[2:]))), pins


def normalize(measured, metrics):
    sizes = {}
    for v in metrics["items"]:
        if v.get("componentType") == "part" and v.get("key") in ("Name", "Designator"):
            a, b, c, d = box(v["bbox"])
            sizes.setdefault(v["designator"], {})[v["key"]] = (ceil(c - a), ceil(d - b))
    library = {}
    for c in measured["components"]:
        if c["componentType"] != "part":
            continue
        ref = c["designator"]
        if ref in library:
            raise ValueError(("duplicate symbol reference, resolve its physical unit first", ref))
        if set(sizes.get(ref, {})) != {"Name", "Designator"}:
            raise ValueError(("measure text", ref))
        library[ref] = [shape(c, angle) for angle in range(0, 360, 90)]
    return sizes, library


def label_area(w):
    a, b = w["points"][0], w["points"][-1]
    x, y = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
    span = sum(9 if ord(c) > 255 else 4.9 for c in w["net"])
    return (x - 8, y, x, y + span) if a[0] == b[0] else (x, y, x + span, y + 8)


def port_direction(m):
    # IN's arrow points to its contact, so the visible body extends backwards.
    return (m["rotation"] + (180 if m["kind"] == "net_port_in" else 0)) % 360


def flag_area(m):
    pt = (m["x"], m["y"])
    if m["kind"].startswith("net_port"):
        return grow(bounds(pt, move(pt, port_direction(m), max(40, 10 + len(m["net"]) * 5))), 6)
    angle = (90 if m["kind"] == "power" else 270) + m["rotation"]
    half = max(10, len(m["net"]) * 2.6)
    x, y = move(pt, angle, 20)
    if angle % 180:
        return min(x, pt[0]) - half, min(y, pt[1]), max(x, pt[0]) + half, max(y, pt[1])
    return min(x, pt[0]), min(y, pt[1]) - half, max(x, pt[0]), max(y, pt[1]) + half


def flag_glyph(m):
    """Native power/ground strokes, in raw sheet units and rotated at the contact.

    Calibrated against exported EasyEDA SVG: GND bars at 10/13/16/19
    with widths 20/14/8/2, and the power tee at 10 with width 10.
    Ports use a separate symbol and are not covered by this calibration.
    """
    kind = m["kind"]
    if kind == "ground":
        strokes = [((0, 0), (0, -10))]
        strokes += [((-w, -d), (w, -d)) for d, w in ((10, 10), (13, 7), (16, 4), (19, 1))]
    elif kind == "power":
        strokes = [((0, 0), (0, 10)), ((-5, 10), (5, 10))]
    else:
        return ()

    def at(p):
        dx, dy = rotate(*p, m["rotation"])
        return m["x"] + dx, m["y"] + dy

    return [(at(a), at(b)) for a, b in strokes]


def rect_clearance(a, b):
    """Unoccupied horizontal/vertical clearance between envelopes (0 if touching)."""
    return max(0, a[0] - b[2], b[0] - a[2], a[1] - b[3], b[1] - a[3])


def flag_caption(m):
    """Native text starts 21 raw from ground contact, 10 raw on a supply flag."""
    if m["kind"].startswith("net_port"):
        pt = (m["x"], m["y"])
        a = port_direction(m)
        width = sum(10 if ord(c) > 255 else 5 for c in m["net"])
        return bounds(move(move(pt, a, 45), a + 90, 4), move(move(pt, a, 45 + width), a - 90, 4))
    g = m["kind"] == "ground"
    start = 21 if g else 10
    angle = (270 if g else 90) + m["rotation"]
    half = sum(5 if ord(c) > 255 else 2.6 for c in m["net"])
    a = move((m["x"], m["y"]), angle, start)
    b = move(a, angle, 8)
    return bounds(move(a, angle + 90, half), move(b, angle - 90, half))


def rectangle(b):
    return dict(zip(("minX", "minY", "maxX", "maxY"), b))


def lettering(plan, sizes, separate_captions=False):
    """Compatible entry for the original planner."""
    return annotation_layout(plan, sizes, separate_captions)


def annotation_layout(plan, sizes, separate_captions=False, mark_text_clearance=0):
    """Find unoccluded native attribute anchors, with coupled alignment for pairs."""
    fixed = [
        grow(c["bbox"], 0.25 if c["bbox"][3] - c["bbox"][1] < 10 else 1) for c in plan["parts"].values()
    ]
    fixed.extend(grow(bounds(a, b), 1) for a, b, *_ in edges(plan))
    for pin, (x, y, ang) in plan["pins"].items():
        body = plan["parts"][pin.rsplit(".", 1)[0]]["bbox"]
        lead = (min(max(x, body[0]), body[2]), min(max(y, body[1]), body[3]))
        fixed.append(grow(bounds((x, y), lead), 3))
    captions = [flag_caption(m) for m in plan["marks"]]
    for m, caption in zip(plan["marks"], captions):
        for key, t in plan["parts"].items():
            if intersects(caption, t["bbox"]):
                raise ValueError(("flag-caption-body", key, m["net"], caption))
    fixed.extend(flag_area(m) for m in plan["marks"])
    fixed.extend(label_area(w) for w in plan["wires"] if w["label"])
    clear_captions = [
        r for m, r in zip(plan["marks"], captions) if m["kind"] in ("power", "ground")
    ]
    items = []
    cores = sorted(
        plan["parts"].items(), key=lambda x: (-sizes[x[1]["ref"]]["Name"][0], x[1]["y"], x[1]["x"])
    )
    for key, v in cores:
        x, y = v["x"], v["y"]
        a, b, c, d = v["bbox"]
        lines = sizes[v["ref"]]
        width = max(w for w, h in lines.values())
        tall = (d - b > c - a and c - a < 22) or (c - a < 21 and d - b < 22 and v["rotation"] % 180)
        l, r = 5 * (a // 5), up(c)
        top, bot = up(d), 5 * (b // 5) - 10
        mid = tick((a + c - width) / 2)

        def pair_candidates(tall=tall, l=l, r=r, width=width, y=y, x=x, mid=mid, top=top, bot=bot):
            for delta in [0, 5, 10, 15, 20, 25, 30]:
                for side in [1, 0] if tall else [0, 1]:
                    if side:
                        for left in [r + 5 + delta, l - up(width) - 5 - delta]:
                            for delta_y in [0, 5, -5, 10, -10]:
                                yield [(left, y + delta_y), (left, y + delta_y - 10)]
                    else:
                        for left in dict.fromkeys([mid, l, r - up(width), x + 10, l - 10]):
                            yield [(left, top + delta), (left, bot - delta)]

        def rect(k, p, lines=lines):
            w, h = lines[k]
            return p[0], p[1], p[0] + w, p[1] + h

        def legal(area):
            return (
                not any(intersects(area, t) for t in captions)
                and not any(rect_clearance(area, t) < mark_text_clearance for t in clear_captions)
                and not any(intersects(area, t) for t in fixed)
            )

        keys = ["Designator", "Name"]
        all_pairs = list(pair_candidates())
        candidates = list(all_pairs)
        # When two narrow symbols fill a single row, avoid interleaving their two captions.
        if tall and separate_captions:
            close = [
                v2["x"] - x
                for k2, v2 in plan["parts"].items()
                if k2 != key and v2["y"] == y and abs(v2["x"] - x) <= 65
            ]
            if len(close) == 1:
                side = close[0]
                candidates.sort(key=lambda pair: (pair[0][0] - x) * side >= 0)
        if c - a > 40 and not (
            separate_captions
            and any(
                pin.rsplit(".", 1)[0] == key and angle % 180 for pin, (_, _, angle) in plan["pins"].items()
            )
        ):
            # Package labels prefer the free top and bottom edges, independently.
            candidates = []
        if d - b < 10 and c - a > d - b:
            row_width = up(lines["Designator"][0]) + 5 + lines["Name"][0]
            u = tick(x - row_width / 2)
            inline = [[(u, h), (u + up(lines["Designator"][0]) + 5, h)] for h in (top, bot)]
            candidates[1:1] = inline
        choice = next(
            (pair for pair in candidates if all(legal(rect(k, p)) for k, p in zip(keys, pair))), None
        )
        for i, k in enumerate(keys):
            if choice:
                pt = choice[i]
            else:
                w, _ = lines[k]
                extras = [
                    (u, h)
                    for h in (
                        [top, top + 5, top + 10, top + 15, top + 20]
                        if i == 0
                        else [bot, bot - 5, bot - 10, bot - 15, bot - 20]
                    )
                    for u in range(int(l), int(r - up(w)) + 1, 5)
                ]
                if not candidates:
                    # Locate IC attributes independently, falling back to side candidates when top/bot have vertical pins.
                    extras += [
                        pair[i] for pair in all_pairs if pair[0][1] >= top and pair[1][1] <= bot
                    ]
                    extras += [
                        pair[i] for pair in all_pairs if not (pair[0][1] >= top and pair[1][1] <= bot)
                    ]
                if "enclosure" in v:
                    extras.extend((mid, h) for h in range(int(bot) - 25, int(bot) - 135, -5))
                pt = next((q for q in extras + [pair[i] for pair in candidates] if legal(rect(k, q))), None)
            if pt is None:
                raise ValueError(("no text slot", key, k))
            pt = tuple(map(int, pt))
            area = rect(k, pt)
            fixed.append(area)
            plan["attrs"].setdefault(key, {})[k] = list(pt)
            items.append({"designator": v["ref"], "key": k, "id": key + "." + k, "bbox": rectangle(area)})
    plan["predicted"] = items
    return list(map(int, [5 * (t // 5) if i < 2 else up(t) for i, t in enumerate(extent(fixed))]))
