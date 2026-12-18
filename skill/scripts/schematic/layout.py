"""Pin-relative schematic construction. Unit = EasyEDA raw. Y increases upwards."""

from collections import defaultdict
from itertools import combinations, pairwise
from math import ceil


def rotate(x, y, angle):
    return {0: (x, y), 90: (-y, x), 180: (-x, -y), 270: (y, -x)}[angle % 360]


def unplace(symbol, x, y):
    """Native editor mirrors in sheet space after rotation."""
    dx = x - symbol["x"]
    return rotate(-dx if symbol.get("mirror") else dx, y - symbol["y"], -symbol["rotation"])


def unplace_angle(symbol, angle):
    return ((180 - angle if symbol.get("mirror") else angle) - symbol["rotation"]) % 360


def box(b):
    return tuple(b[k] for k in ("minX", "minY", "maxX", "maxY"))


def bounds(a, b):
    return min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])


def intersects(a, b, margin=0):
    return max(a[0], b[0]) <= min(a[2], b[2]) + margin and max(a[1], b[1]) <= min(a[3], b[3]) + margin


def on(p, a, b):
    return intersects((*p, *p), bounds(a, b)) and (p[0] - a[0]) * (b[1] - a[1]) == (p[1] - a[1]) * (
        b[0] - a[0]
    )


def segments(w):
    pts = list(map(tuple, w["points"]))
    return pairwise(pts)


def repeated_channel(roles, base, step, columns=None):
    """Translate an ordered row or matrix, preserving signal ordering."""
    columns = columns or len(roles)
    return {
        r: (base[0] + i % columns * step[0], base[1] - i // columns * step[1]) for i, r in enumerate(roles)
    }


def functional_partition(sheet, rows, keepouts=(), gap=10, margin=25):
    """Pack rows of (weight,title,zone), trimming at right-hand title blocks."""
    x0, y0, x1, y1 = sheet
    top = y1 - margin
    result = {}
    for h, items in rows:
        bottom = top - h
        if bottom < y0 + margin:
            raise ValueError("sheet height")
        x = x0 + margin
        end = min([x1 - margin] + [k[0] - gap for k in keepouts if bottom <= k[3] and top >= k[1]])
        free = end - x - (len(items) - 1) * gap
        total = sum(i[0] for i in items)
        for i, (weight, title, zone) in enumerate(items):
            right = end if i == len(items) - 1 else x + 5 * round(free * weight / total / 5)
            if right - x < 50 or zone in result:
                raise ValueError(zone)
            result[zone] = {"rect": [x, bottom, right, top], "title": title}
            x = right + gap
        top = bottom - gap
    return result


def topology(spec):
    ir = spec["connectivity"]
    nets = {n["id"]: n["name"] for n in ir["nets"]}
    pins = {}
    for link in ir["connections"]:
        key = link["componentId"] + "." + link["pinNumber"]
        if key in pins:
            raise ValueError(key)
        pins[key] = nets[link["netId"]]
    return pins


class Drawing:
    def __init__(self, spec, measured, frames):
        self.spec = spec
        self.frames = frames
        self.parts = {}
        self.wires = []
        self.marks = []
        self.attrs = {}
        self.pins = {}
        self.nets = topology(spec)
        self.refs = {c["id"]: c["ref"] for c in spec["connectivity"]["components"]}
        self.lib = {c["designator"]: c for c in measured["components"] if c["componentType"] == "part"}
        self.groups = []
        self.exceptions = []
        self.channels = []
        self.pinOwners = dict(spec["intent"].get("pinOwners", {}))
        self.zone = ""
        self.roles = {}

    def area(self, zone):
        self.zone = zone
        self.roles = self.spec["intent"]["roles"][zone]
        return self

    def key(self, s):
        role, n = s.rsplit(".", 1)
        return self.roles.get(role, role) + "." + n

    def pos(self, p):
        return tuple(self.pins[self.key(p)][:2]) if isinstance(p, str) else tuple(p)

    def net(self, p):
        return self.nets[self.key(p)]

    def put(self, role, x, y, angle=0, mirror=False):
        ref = self.roles[role]
        if ref in self.parts:
            raise ValueError(ref)
        c = self.lib[self.refs[ref]]

        def transform(px, py):
            dx, dy = unplace(c, px, py)
            dx, dy = rotate(-dx if mirror else dx, dy, angle)
            return x + dx, y + dy

        b = box(c["bbox"])
        bb = tuple(round(v, 6) for v in bounds(transform(*b[:2]), transform(*b[2:])))
        self.parts[ref] = {
            "zone": self.zone,
            "x": x,
            "y": y,
            "rotation": angle,
            "bbox": bb,
            "ref": self.refs[ref],
        }
        if "enclosure" in c:
            self.parts[ref]["enclosure"] = c["enclosure"]
        if mirror:
            # Native editor mirrors in sheet space after rotating. Our local
            # transform is rotation after reflection, so invert the stored angle.
            self.parts[ref]["rotation"] = (-angle) % 360
            self.parts[ref]["mirror"] = True
        for p in c["pins"]:
            k = ref + "." + p["pinNumber"]
            a = unplace_angle(c, p["rotation"])
            self.pins[k] = [*transform(p["x"], p["y"]), ((180 - a if mirror else a) + angle) % 360]
        return ref

    def attr(self, role, kind, x, y):
        self.attrs.setdefault(self.roles[role], {})[kind] = [x, y]

    def orient(self, role, net, direction):
        pins = self.lib[self.refs[self.roles[role]]]["pins"]
        (p,) = [p for p in pins if self.nets.get(self.roles[role] + "." + p["pinNumber"]) == net]
        return (direction - unplace_angle(self.lib[self.refs[self.roles[role]]], p["rotation"])) % 360

    def path(self, *points, net=None, label=False):
        names = {self.net(p) for p in points if isinstance(p, str)}
        if net:
            names.add(net)
        if len(names) != 1:
            raise ValueError((points, names))
        pts = []
        for p in points:
            q = self.pos(p)
            if pts and pts[-1] == q:
                continue
            if pts and q[0] != pts[-1][0] and q[1] != pts[-1][1]:
                raise ValueError(("diagonal", points, pts[-1], q))
            pts.append(q)
        if len(pts) > 1:
            self.wires.append({"zone": self.zone, "net": names.pop(), "points": pts, "label": label})

    def boundary_connection(self, p, offset, kind="label", rotation=0, net=None):
        x, y = self.pos(p)
        end = (x + offset[0], y + offset[1])
        n = net or self.net(p)
        self.path(p, end, net=n, label=kind == "label")
        if kind != "label":
            self.mark(n, end, kind, rotation)

    def mark(self, n, p, kind, rotation=0):
        x, y = self.pos(p)
        self.marks.append({"zone": self.zone, "x": x, "y": y, "kind": kind, "net": n, "rotation": rotation})

    def shared_rail(self, points, axis, level, net=None):
        """Project taps onto one bus. Avoid superimposed duplicate branches."""
        names = {self.net(p) for p in points if isinstance(p, str)}
        if net:
            names.add(net)
        if len(names) != 1:
            raise ValueError(("rail", names))
        n = names.pop()
        taps = defaultdict(list)
        i = "xy".index(axis)
        for p in points:
            q = self.pos(p)
            taps[q[i]].append(q[1 - i])

        def xy(a, b):
            return (a, b) if not i else (b, a)

        for a, vs in taps.items():
            self.path(xy(a, min(vs + [level])), xy(a, max(vs + [level])), net=n)
        self.path(xy(min(taps), level), xy(max(taps), level), net=n)
        self.require(*[p for p in points if isinstance(p, str)])

    def require(self, *pins):
        if len(pins) > 1:
            if len({self.net(p) for p in pins}) != 1:
                raise ValueError(pins)
            self.groups.append([self.key(p) for p in pins])

    def terminal(self, role, net):
        keys = [role + "." + p["pinNumber"] for p in self.lib[self.refs[self.roles[role]]]["pins"]]
        return next(k for k in keys if self.nets.get(self.key(k)) == net)

    def bind_owner(self, role, pin):
        key, owner = self.roles[role], self.key(pin)
        if self.pinOwners.setdefault(key, owner) != owner:
            raise ValueError(("conflicting owner", key, owner))
        self.require(pin, self.terminal(role, self.net(pin)))

    def channel_row(self, roles, base, step, columns=None):
        self.channels.append(
            {
                "zone": self.zone,
                "ids": [self.roles[r] for r in roles],
                "columns": columns or len(roles),
                "step": step,
            }
        )
        return repeated_channel(roles, base, step, columns)

    def parallel_bank(self, roles, net, other, x, y, pitch, top, bottom):
        widths = []
        for role in roles:
            symbol = self.lib[self.refs[self.roles[role]]]
            b = symbol["bbox"]
            axis = "Y" if (self.orient(role, net, 90) - symbol["rotation"]) % 180 else "X"
            widths.append(b["max" + axis] - b["min" + axis])
        pitch = max(pitch, 5 * ceil((max(widths) + 30) / 5))
        for role, (px, py) in repeated_channel(roles, (x, y), (pitch, 0)).items():
            self.put(role, px, py, self.orient(role, net, 90))
        for n, level in [(net, top), (other, bottom)]:
            ends = [self.terminal(r, n) for r in roles]
            if any(not bottom < self.pos(p)[1] < top for p in ends):
                raise ValueError("bank span")
            self.shared_rail(ends, "x", level)
        return x + pitch * (len(roles) - 1)

    def pin_decoupling(self, pins, roles, ground, x, y, pitch, top, bottom):
        supply = self.net(pins[0])
        for role in roles:
            if len(pins) == 1:
                self.bind_owner(role, pins[0])
            elif self.roles[role] in self.pinOwners:
                raise ValueError(("exclusive decoupling needs one supply pin", role))
        end = self.parallel_bank(roles, supply, ground, x, y, pitch, top, bottom)
        terms = [self.terminal(r, supply) for r in roles]
        self.require(*pins, *terms)
        for p in pins:
            px, py = self.pos(p)
            angle = self.pins[self.key(p)][2]
            tap = min((x, end), key=lambda u: abs(u - px))
            if angle % 180:
                self.path(p, (px, top), (tap, top))
            else:
                self.path(p, (tap, py), (tap, top))
        return end

    def continuous_path(self, *pins):
        """Select a clear straight, elbow or dogleg route, constrained by outward pins."""
        for p, q in pairwise(pins):
            n = self.net(p)
            if self.net(q) != n:
                raise ValueError("different nets")
            a, b = self.pos(p), self.pos(q)

            def escape(k):
                x, y, r = self.pins[self.key(k)]
                dx, dy = rotate(5, 0, r)
                return x + dx, y + dy

            l, r = escape(p), escape(q)
            candidates = [[a, l, (l[0], r[1]), r, b], [a, l, (r[0], l[1]), r, b]]
            for i in range(0, 85, 5):
                for sign in (-1, 1):
                    x = 5 * round((l[0] + r[0]) / 10) + sign * i
                    y = 5 * round((l[1] + r[1]) / 10) + sign * i
                    candidates += [[a, l, (x, l[1]), (x, r[1]), r, b], [a, l, (l[0], y), (r[0], y), r, b]]

            def cost(path, n=n):
                length = 0
                for u, v in pairwise(path):
                    if u == v:
                        continue
                    if any(intersects(bounds(u, v), t["bbox"]) for t in self.parts.values()):
                        return float("inf")
                    if any(on(z[:2], u, v) and self.nets.get(k) != n for k, z in self.pins.items()):
                        return float("inf")
                    for w in self.wires:
                        if w["net"] == n:
                            continue
                        for f, g in segments(w):
                            if any([on(u, f, g), on(v, f, g), on(f, u, v), on(g, u, v)]):
                                return float("inf")
                            if intersects(bounds(f, g), bounds(u, v)):
                                length += 100
                    length += abs(u[0] - v[0]) + abs(u[1] - v[1]) + 3
                return length

            value, best = min((cost(t), t) for t in candidates)
            if value == float("inf"):
                raise ValueError(("no route", p, q))
            self.path(*best, net=n)
            self.require(p, q)

    def series_chain(self, source, roles, target, x, pitch):
        prev = source
        for i, r in enumerate(roles):
            n = self.net(prev)
            self.put(r, x + i * pitch, self.pos(prev)[1], self.orient(r, n, 180))
            first = self.terminal(r, n)
            self.continuous_path(prev, first)
            prev = next(
                r + "." + p["pinNumber"]
                for p in self.lib[self.refs[self.roles[r]]]["pins"]
                if self.net(r + "." + p["pinNumber"]) != n
            )
        if target:
            self.continuous_path(prev, target)
        return prev

    def feedback_loop(self, fb, upper, lower, out, gnd, x, high, mid, low, pitch):
        n = self.net(fb)
        end = self.parallel_bank(upper, out, n, x, 5 * round((high + mid) / 10), pitch, high, mid)
        self.put(lower, x, 5 * round((mid + low) / 10), self.orient(lower, n, 90))
        px, py = self.pos(fb)
        dx, dy = rotate(20, 0, self.pins[self.key(fb)][2])
        self.path(fb, (px + dx, py + dy), (px + dx, mid), (x, mid), self.terminal(lower, n))
        self.path(self.terminal(lower, gnd), (x, low))
        self.require(fb, self.terminal(lower, n), *[self.terminal(a, n) for a in upper])
        return end

    def core_periphery(self, core, pin, role, side, distance, angle):
        """Place a prescribed peripheral relative to its own core pin."""
        p = core + "." + str(pin)
        x, y = self.pos(p)
        dx, dy = rotate(distance, 0, side)
        self.put(role, x + dx, y + dy, angle)
        self.require(p, self.terminal(role, self.net(p)))

    def plan(self):
        return {
            k: getattr(self, k)
            for k in (
                "parts",
                "frames",
                "pins",
                "wires",
                "marks",
                "groups",
                "attrs",
                "exceptions",
                "channels",
                "pinOwners",
            )
        }


def branch_families(spec, zone, owners_by_part=None):
    """Derive candidates, not permissions. Never infer ownership across local decouplers.

    For each pair of declared rails, collect two-terminal loads and two-device
    paths with unique intermediate nodes. A regulator node with multiple possible
    lower legs is intentionally left for a feedback recipe.
    """
    nets = topology(spec)
    roles = spec["intent"]["roles"][zone]
    local = defaultdict(list)
    for k, n in nets.items():
        key = k.rsplit(".", 1)[0]
        local[key].append(n)
    rails = spec["intent"]["rails"]
    pairs = {role: ns for role, key in roles.items() if len(ns := local[key]) == 2 and len(set(ns)) == 2}
    result = []
    for high, low in combinations(rails, 2):
        paths = []
        for role, ns in pairs.items():
            if high not in ns:
                continue
            mid = next(n for n in ns if n != high)
            if mid == low:
                paths.append([role])
                continue
            if mid in rails:
                continue
            tails = [r for r, ends in pairs.items() if set(ends) == {mid, low}]
            heads = [r for r, ends in pairs.items() if set(ends) == {mid, high}]
            if len(heads) == len(tails) == 1:
                paths.append([role, tails[0]])
        protected = {**spec["intent"].get("pinOwners", {}), **(owners_by_part or {})}
        groups = defaultdict(list)
        for path in paths:
            owners = {protected[roles[r]] for r in path if roles[r] in protected}
            if len(owners) > 1:
                continue
            groups[next(iter(owners), None)].append(path)
        for owner, branches in groups.items():
            if len(branches) > 1:
                result.append({"high": high, "low": low, "branches": branches, "owner": owner})
    return result


def place_branches(d, family, x, top, bottom, pitch=60):
    """One supply and return per selected family, with distinct signal midpoints."""
    owners = d.pinOwners
    if len({owners.get(d.roles[r]) for path in family["branches"] for r in path}) > 1:
        raise ValueError("independent pin owners")
    high, low = family["high"], family["low"]
    heads = []
    tails = []
    taps = []
    for j, branch in enumerate(family["branches"]):
        if len(branch) not in (1, 2):
            raise ValueError(branch)
        cx = x + pitch * j
        if len(branch) == 1:
            d.put(branch[0], cx, 5 * round((top + bottom) / 10), d.orient(branch[0], high, 90))
        else:
            r, c = branch
            d.put(r, cx, 5 * round((3 * top + bottom) / 20), d.orient(r, high, 90))
            d.put(c, cx, 5 * round((top + 3 * bottom) / 20), d.orient(c, low, 270))
            (mid,) = [
                d.net(r + "." + q["pinNumber"])
                for q in d.lib[d.refs[d.roles[r]]]["pins"]
                if d.net(r + "." + q["pinNumber"]) != high
            ]
            upper = d.terminal(r, mid)
            lower = d.terminal(c, mid)
            if d.pos(upper)[1] <= d.pos(lower)[1]:
                raise ValueError("insufficient branch height")
            d.path(upper, lower)
            d.require(upper, lower)
            taps.append((mid, (cx, 5 * round((top + bottom) / 10))))
        heads.append(d.terminal(branch[0], high))
        tails.append(d.terminal(branch[-1], low))
    d.shared_rail(heads, "x", top)
    d.shared_rail(tails, "x", bottom)
    d.boundary_connection((x, top), (0, 10), "power", net=high)
    d.boundary_connection(
        (x, bottom),
        (0, -10),
        "ground" if low in d.spec["intent"].get("returns", [d.spec["intent"]["rails"][-1]]) else "power",
        net=low,
    )
    for n, point in taps:
        d.boundary_connection(point, (pitch - 15, 0), net=n)
    return taps
