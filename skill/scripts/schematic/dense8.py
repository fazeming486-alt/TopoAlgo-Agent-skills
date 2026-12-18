"""Local, pin-relative layouts for dense sheets. Coordinates are native raw units, Y up."""

from collections import defaultdict
from math import ceil

from layout import bounds, box, rotate


def textwidth(s):
    return max(10, ceil(sum(4.65 if ord(q) < 256 else 8 for q in s)))


def flip(b, x, y):
    return [round(v, 6) for v in (b[0] + x, b[1] + y, b[2] + x, b[3] + y)]


def pose(u, x, y, angle):
    def point(a, b):
        i, j = rotate(a, b, angle)
        return (round(i + x, 6), round(j + y, 6))

    a, b, c, d = box(u["bbox"])
    return list(bounds(point(a, b), point(c, d))), {
        p["pinNumber"]: [*point(p["x"], p["y"]), (p["rotation"] + angle) % 360] for p in u["pins"]
    }


def empty():
    return dict(
        parts={}, pins={}, groups=[], wires=[], marks=[], texts=[], notes=[], states={}, families=[]
    )


def orientation(b, k):
    axes = [p["rotation"] % 180 for p in b.units[k]["pins"]]
    return 90 if axes.count(90) > axes.count(0) else 0


def inline_pair(b, k):
    """A two-pin connector may have same-side contacts. It needs core escapes."""
    pins = b.units[k]["pins"]
    if len(pins) != 2 or len(b.by[k]) != 2:
        return False
    p, q = pins
    dx, dy = rotate(q["x"] - p["x"], q["y"] - p["y"], -p["rotation"] % 360)
    return (q["rotation"] - p["rotation"]) % 360 == 180 and dy == 0 and dx < 0


def breadth(b, k):
    # Transverse room needed around the pin axis, including asymmetric bodies.
    unit = b.units[k]
    p = unit["pins"][0]
    r, pts = pose(unit, 0, 0, -p["rotation"] % 360)
    y = pts[p["pinNumber"]][1]
    return max(abs(y - r[1]), abs(y - r[3]))


class Tile:
    def __init__(self, b, z):
        self.b = b
        self.z = z
        self.d = empty()

    def put(self, k, x=0, y=0, a=0):
        if k in self.d["parts"]:
            raise ValueError(("duplicate", k))
        u = self.b.units[k]
        r, pins = pose(u, x, y, a)
        self.d["parts"][k] = dict(
            x=x, y=y, rotation=a, bbox=r, unit=u["unit"], identity=self.b.card[k]["code"]
        )
        for h, p in pins.items():
            self.d["pins"][k + "." + h] = p
            n = self.b.tables[k][h]
            if n.startswith("!"):
                self.d["states"][k + "." + h] = n
        return r

    def text(self, s, x, y, align=1, kind="part", owner=""):
        if not s:
            return
        w = textwidth(s)
        x = x if align == 1 else x - w if align == -1 else x - w / 2
        item = dict(text=s, bbox=[x, y - 4, x + w, y + 4], kind=kind, owner=owner)
        self.d["texts"].append(item)
        if kind == "note":
            self.d["notes"].append(dict(ref=owner, owner=self.b.owner[owner], text=s, rect=item["bbox"]))

    def wire(self, n, *pts):
        pts = [list(pt[:2]) for j, pt in enumerate(pts) if not j or list(pt[:2]) != list(pts[j - 1][:2])]
        if len(pts) > 1:
            self.d["wires"].append(dict(net=n, zone=self.z, label=False, points=pts))

    def mark(self, n, x, y, s=1):
        if n.startswith(("$", "!")):
            raise ValueError(("non-visible network", n))
        self.d["marks"].append(dict(net=n, x=x, y=y, kind="name", zone=self.z))
        self.text(n, x + 2 * s, y + 5, s, "net", n)

    def lead(self, n, x, y, s, width=0):
        self.wire(n, (x, y), (x + s * max(textwidth(n) + 6, width), y))
        self.mark(n, x, y, s)

    def along(self, k, n, x, y, a):
        # Place the near terminal at (x,y), return the other terminal position.
        u = self.b.units[k]
        p, q = sorted(u["pins"], key=lambda t: self.b.tables[k][t["pinNumber"]] != n)
        rot = (a + 180 - p["rotation"]) % 360
        dx, dy = rotate(p["x"], p["y"], rot)
        r = self.put(k, x - dx, y - dy, rot)
        end = self.d["pins"][k + "." + q["pinNumber"]]
        return r, end, self.b.tables[k][q["pinNumber"]]

    def describe(self, k, r, s=1, vertical=True):
        card = self.b.card[k]
        v = card["value"]
        if vertical:
            x = r[2] + 3 if s == 1 else r[0] - 3
            y = (r[1] + r[3]) / 2
            self.text(k, x, y + 5, s, owner=k)
            self.text(v, x, y - 5, s, owner=k)
        else:
            x = (r[0] + r[2]) / 2
            self.text(k, x, r[3] + 6, 0, owner=k)
            self.text(v, x, r[1] - 6, 0, owner=k)

    def bank(self, items, n, x, y, s, cols):
        ret = next(iter(self.b.by[items[0]] - {n}))
        radius = max(breadth(self.b, k) for k in items)
        label = max(max(textwidth(self.b.card[k]["value"]), textwidth(k)) for k in items)
        pitch = max(46 if cols <= 5 else 58, ceil(label + 2 * radius + 6))
        cols = min(cols, len(items))
        warned = {v[1] for v in self.b.warnings if v[0] == "推测归属"}
        rows = ceil(len(items) / cols)
        gx = x + s * (cols * pitch + 10)
        self.mark(n, x, y, s)
        for i in range(rows):
            line = items[i * cols : (i + 1) * cols]
            yt = y - (84 if cols <= 5 else 90) * i
            yb = yt - 60
            if i:
                self.wire(n, (x, yt + (84 if cols <= 5 else 90)), (x, yt))
            self.wire(n, (x, yt), (x + s * (15 + pitch * (len(line) - 1)), yt))
            self.wire(ret, (x + s * 15, yb), (gx, yb))
            if i:
                self.wire(ret, (gx, yb + (84 if cols <= 5 else 90)), (gx, yb))
            else:
                self.mark(ret, gx, yb, -s)
            notes = []
            for j, k in enumerate(line):
                tx = x + s * (15 + pitch * j)
                p, q = self.b.units[k]["pins"]
                offset = (60 - abs(p["x"] - q["x"]) - abs(p["y"] - q["y"])) / 2
                if offset < 3:
                    raise ValueError(("bank span", k))
                r, end, other = self.along(k, n, tx, yt - offset, 270)
                self.wire(n, (tx, yt), (tx, yt - offset))
                self.wire(other, end, (tx, yb))
                self.describe(k, r, s)
                if k in warned:
                    notes.append(k)
            if notes:
                caption = "、".join(notes) + " 推测归属"
                self.text(caption, x + s * 10, yb - 9, s, "note", notes[0])
                for k in notes[1:]:
                    self.d["notes"].append(
                        dict(ref=k, owner=self.b.owner[k], text=caption, rect=self.d["texts"][-1]["bbox"])
                    )
        return rows

    def core(self, k, links, banks, cols):
        b = self.b
        body = self.put(k, a=orientation(b, k))
        pins = [
            (p["pinNumber"], self.d["pins"][k + "." + p["pinNumber"]], b.tables[k][p["pinNumber"]])
            for p in b.units[k]["pins"]
        ]
        high = max([body[3]] + [t[1] for _, t, _ in pins])
        upcount = sum(1 for _, t, _ in pins if t[2] == 90)
        downcount = sum(1 for _, t, _ in pins if t[2] == 270)

        def caption_start(text, angle):
            exits = [t[0] for _, t, n in pins if t[2] == angle and (k, n, angle) in banks]
            return min(body[0], min(exits) - 5 - textwidth(text)) if exits else body[0]

        self.text(
            k.replace("@", "."),
            caption_start(k, 90),
            high + 10 + (30 + 14 * upcount if upcount else 0),
            1,
            owner=k,
        )
        self.text(
            b.card[k]["model"],
            caption_start(b.card[k]["model"], 270),
            min([body[1]] + [t[1] for _, t, _ in pins]) - 11 - (30 + 14 * downcount if downcount else 0),
            1,
            owner=k,
        )
        if len(pins) == 1:
            p, t, n = pins[0]
            if body[0] < t[0] < body[2] and body[1] < t[1] < body[3] and not n.startswith("!"):
                tip = (body[2] + 8, t[1])
                self.wire(n, t, tip)
                self.lead(n, *tip, 1)
                return
        for angle in [0, 180, 90, 270]:
            terms = [t for t in pins if t[1][2] == angle]
            if not terms:
                continue
            s = 1 if angle in [0, 90] else -1
            if angle % 180:
                # For vertical supply pins, take the common rail beyond the
                # IC captions before turning into the local capacitor bank.
                fed = {n for _, _, n in terms if (k, n, angle) in banks}
                if fed:
                    if len(fed) != 1:
                        raise ValueError(("multiple vertical supplies", k, angle))
                    supply = next(iter(fed))
                    items = banks.pop((k, supply, angle))
                    selected = [(p, t) for p, t, n in terms if n == supply]
                    terms = [row for row in terms if row[2] != supply]
                    top = max(s * r for t in self.d["texts"] for r in (t["bbox"][1], t["bbox"][3]))
                    y = s * (top + 24 + (90 * ceil(len(items) / cols) if s > 0 else 0))
                    xs = [p[0] for _, p in selected]
                    for _, t in selected:
                        self.wire(supply, t, (t[0], y))
                    x = max(xs) + 16
                    self.wire(supply, (min(xs), y), (x, y))
                    self.bank(items, supply, x, y, 1, cols)
                    self.d["groups"].append(
                        [k + "." + p for p, _ in selected]
                        + [c + "." + q for c in items for q, n in b.tables[c].items() if n == supply]
                    )
                    if not terms:
                        continue
                if (
                    len(terms) > 1
                    and len({t[2] for t in terms}) == 1
                    and not terms[0][2].startswith(("!", "$"))
                ):
                    y = (max(t[1][1] * s for t in terms) + 16) * s
                    xs = [t[1][0] for t in terms]
                    n = terms[0][2]
                    for p, t, _ in terms:
                        self.wire(n, t, (t[0], y))
                    self.wire(n, (min(xs), y), (max(xs), y))
                    self.d["groups"].append([k + "." + p for p, _, _ in terms])
                    self.lead(n, min(xs), y, -1)
                    continue
                for j, (p, (x, y, _), n) in enumerate(sorted(terms, key=lambda t: t[1][0])):
                    if n.startswith("!"):
                        continue
                    yy = y + s * (30 + 14 * j)
                    self.wire(n, (x, y), (x, yy))
                    if not n.startswith("$"):
                        self.lead(n, x, yy, -1)
                continue
            start = max(t[1][0] * s for t in terms) * s
            groups = defaultdict(list)
            for p, t, n in sorted(terms, key=lambda t: -t[1][1]):
                if not n.startswith("!"):
                    groups[n].append((p, t))
            if not groups:
                continue
            width = max([textwidth(n) + 8 for n in groups if not n.startswith("$")] + [40])
            many = sum(len(ps) > 1 for ps in groups.values())
            outer = start + s * (14 + many * 6 + (36 if any(links.get((k, n)) for n in groups) else 0))
            idx = 0
            entries = []
            for n, ps in groups.items():
                pins0 = [k + "." + p for p, _ in ps]
                if len(ps) > 1:
                    self.d["groups"].append(pins0)
                    idx += 1
                    tx = start + s * (6 + idx * 6)
                    for p, t in ps:
                        self.wire(n, t, (tx, t[1]))
                    self.wire(n, (tx, ps[0][1][1]), (tx, ps[-1][1][1]))
                    at = ps[len(ps) // 2][1][1]
                    self.wire(n, (tx, at), (outer, at))
                else:
                    at = ps[0][1][1]
                    self.wire(n, ps[0][1], (outer, at))
                bank = banks.pop((k, n, angle), [])
                items = links.pop((k, n), [])
                ht = (
                    (84 if cols <= 5 else 90) * ceil(len(bank) / cols)
                    if bank
                    else 80
                    if any(b.card[r]["kind"] == "D" for r in items) or len(items) > 1
                    else 48
                    if items
                    else 10
                )
                entries.append([at, n, bank, items, ht])
            # Spread dense exits monotonically. Short fanouts are tried before larger envelopes.
            entries.sort(reverse=True)
            levels = []
            for j, (at, n, bank, items, ht) in enumerate(entries):
                levels.append(
                    at if not j else min(at, levels[-1] - max(entries[j - 1][4], 25 if items else 10))
                )
            shift = round((entries[-1][0] - levels[-1]) / 2)
            if len(terms) > 25:
                shift = 0
            if any(q[2] for q in entries) and len(terms) > 12:
                shift = min(shift, 45)
            levels = [y + shift for y in levels]
            self.d["families"].append(dict(symbol=k, angle=angle, order=[q[1] for q in entries]))
            bends = [(i, y) for i, y in enumerate(levels) if y != entries[i][0]]
            # Upper paths bend first when moving up. Lower paths bend first when moving down.
            lanes = [i for i, y in bends if y > entries[i][0]] + [
                i for i, y in reversed(bends) if y < entries[i][0]
            ]
            origin = outer + s * ((42 if any(q[3] for q in entries) else 10) + len(lanes) * 5)
            ground = []
            for j, ((at, n, bank, items, ht), y) in enumerate(zip(entries, levels)):
                bend = outer + s * (5 + lanes.index(j) * 5) if j in lanes else outer
                self.wire(n, (outer, at), (bend, at), (bend, y), (origin, y))
                if bank:
                    self.bank(bank, n, origin, y, s, cols)
                elif items:
                    startx = origin
                    shunts = [r for r in items if b.card[r]["kind"] == "D" and b.by[r] & b.returns]
                    series = [r for r in items if r not in shunts]
                    if len(shunts) > 1 or len(series) > 1:
                        raise ValueError(("complex junction", n, items))
                    if shunts:
                        r = shunts[0]
                        self.wire(n, (origin, y), (origin, y - 9))
                        bb, tail, ret = self.along(r, n, origin, y - 9, 270)
                        self.describe(r, bb, -s)
                        ground.append((ret, tail))
                    if series:
                        r = series[0]
                        startx = origin + max(40, textwidth(n) + 12) * s
                        self.wire(n, (origin, y), (startx, y))
                        bb, tail, other = self.along(r, n, startx, y, angle)
                        self.describe(r, bb, s, False)
                        self.lead(other, tail[0], tail[1], s, width)
                        if not n.startswith("$"):
                            self.mark(n, origin, y, s)
                    else:
                        self.lead(n, origin, y, s, width)
                elif not n.startswith("$"):
                    self.lead(n, origin, y, s, width)
            for net in sorted({n for n, p in ground}):
                ends = [p for n, p in ground if n == net]
                gx = origin + s * (width + 160)
                for t in ends:
                    self.wire(net, t, (gx, t[1]))
                self.wire(net, (gx, ends[0][1]), (gx, ends[-1][1]))
                self.mark(net, gx, ends[-1][1], -s)

    def railbank(self, ks, n):
        # Keep intermediate signals independent. Only share the outer rail when endpoints match.
        rows = []
        y = 0
        previous = 0
        for i, k in enumerate(ks):
            radius = breadth(self.b, k)
            if i:
                y -= max(44, ceil(previous + radius + 24))
            previous = radius
            bb, end, other = self.along(k, n, 26, y, 0)
            self.wire(n, (0, y), (26, y))
            self.describe(k, bb, 1, False)
            rows.append((end, other))
        self.wire(n, (0, 0), (0, rows[-1][0][1]))
        self.lead(n, 0, 0, -1)
        if len({n for end, n in rows}) == 1:
            x = max(end[0] for end, _ in rows) + 22
            for end, other in rows:
                self.wire(other, end, (x, end[1]))
            self.wire(other, (x, 0), (x, end[1]))
            self.lead(other, x, 0, 1)
        else:
            for end, other in rows:
                self.lead(other, end[0], end[1], 1)

    def loose(self, ks):
        y = 0
        previous = 0
        for j, k in enumerate(ks):
            radius = breadth(self.b, k)
            if j:
                y -= max(48, ceil(previous + radius + 24))
            previous = radius
            n = sorted(self.b.by[k], key=lambda n: (n not in self.b.rails, n in self.b.returns, n))[0]
            bb, tail, m = self.along(k, n, 0, y, 0)
            self.lead(n, 0, y, -1)
            self.describe(k, bb, 1, False)
            self.lead(m, tail[0], tail[1], 1)
