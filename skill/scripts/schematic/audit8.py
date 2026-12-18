"""Independent electrical reconstruction and geometric gate for a physical board page."""

from collections import Counter
from itertools import combinations

from allocation8 import physical
from audit import edges
from dense8 import pose, textwidth
from layout import bounds, intersects
from packing8 import PAPER
from proof8 import contacts


def pin_stems(d):
    for key, (u, v, t) in d["pins"].items():
        x, y, X, Y = d["parts"][key.rsplit(".", 1)[0]]["bbox"]
        end = {0: (X, v), 180: (x, v), 90: (u, Y), 270: (u, y)}[t]
        yield key, (u, v), bounds((u, v), end)


def validate(b, z, d):
    w, h = PAPER[d["paper"]]
    if set(d["parts"]) != set(b.members[z]):
        raise ValueError(("symbol inventory", z))
    expected = {}
    pins = {}
    states = {}
    solid = []
    points = []
    texts = []
    for k, v in d["parts"].items():
        u = b.units[k]
        if v["identity"] != b.card[k]["code"] or v["unit"] != u["unit"]:
            raise ValueError(("identity", k))
        body, unit = pose(u, v["x"], v["y"], v["rotation"])
        if body != v["bbox"]:
            raise ValueError(("shape", k))
        solid.append((body, k))
        for num, p in unit.items():
            key = k + "." + num
            pins[key] = p
            x, y, _ = p
            n = b.tables[k][num]
            expected[physical(key)] = n
            if n.startswith("!"):
                states[key] = n
            gap = 3 if n == "!NC" else 0.1
            points.append(([x - gap, y - gap, x + gap, y + gap], key))
    if pins != d["pins"] or states != d["states"]:
        for name, expected_map in (("pins", pins), ("states", states)):
            observed = d[name]
            for key in sorted(set(observed) | set(expected_map)):
                if key not in observed or key not in expected_map or expected_map[key] != observed[key]:
                    raise ValueError(
                        ("terminal or NC mismatch", z, name, key, expected_map.get(key), observed.get(key))
                    )
    for item in d["texts"]:
        r = item["bbox"]
        s = item["text"]
        if r[2] - r[0] + 1e-5 < textwidth(s) or r[3] - r[1] + 1e-5 < 8:
            raise ValueError(("text metrics", s))
        texts.append((r, s))
    for k in d["parts"]:
        if not any(
            t["owner"] == k and t["kind"] == "part" and t["text"] == k.replace("@", ".") for t in d["texts"]
        ):
            raise ValueError(("missing designator", k))
    marks = Counter()
    for m in d["marks"]:
        n = m["net"]
        x, y = m["x"], m["y"]
        marks[n] += 1
        if not any(
            v["kind"] == "net"
            and v["text"] == n
            and v["bbox"][1] == round(y + 1, 6)
            and (v["bbox"][0] == round(x + 2, 6) or v["bbox"][2] == round(x - 2, 6))
            for v in d["texts"]
        ):
            raise ValueError(("invisible marker", n))
    if marks != Counter(t["text"] for t in d["texts"] if t["kind"] == "net"):
        raise ValueError("unbound net text")

    def internal(k, p):
        if p not in pins or p.rsplit(".", 1)[0] != k or len(b.tables[k]) != 1:
            return False
        body = d["parts"][k]["bbox"]
        x, y, angle = pins[p]
        return (
            body[0] < x < body[2]
            and body[1] < y < body[3]
            and x * 2 == body[0] + body[2]
            and y * 2 == body[1] + body[3]
        )

    def own_edge(k, p):
        return (
            p.rsplit(".", 1)[0] == k
            and p in pins
            and any(abs(pins[p][j % 2] - d["parts"][k]["bbox"][j]) <= 0.50001 for j in range(4))
        )

    objects = solid + texts + points
    for (a, u), (c, v) in combinations(objects, 2):
        if intersects(a, c):
            if (
                u in d["parts"]
                and a == d["parts"][u]["bbox"]
                and (c, v) in points
                and (own_edge(u, v) or internal(u, v))
            ):
                continue
            raise ValueError(("collision", u, v, a, c))
    lines = edges(d)
    for key, pt, stem in pin_stems(d):
        for a, c, _, _ in lines:
            if pt not in (a, c) and intersects(bounds(a, c), stem):
                raise ValueError(("line through pin", key, a, c))
        for r, t in texts:
            if intersects(stem, r):
                raise ValueError(("text on pin", key, t))
    for a, c, _, _ in lines:
        rect = bounds(a, c)
        for q, k in solid + texts:
            if intersects(rect, q):
                if k in d["parts"] and q == d["parts"][k]["bbox"]:
                    from layout import rotate

                    if any(
                        internal(k, p) and a == tuple(pt[:2]) and c[1] == a[1] and c[0] > q[2]
                        for p, pt in pins.items()
                    ):
                        continue
                    if any(
                        own_edge(k, p)
                        and tuple(pt[:2]) == u
                        and rotate(1, 0, pt[2])
                        == ((v[0] > u[0]) - (v[0] < u[0]), (v[1] > u[1]) - (v[1] < u[1]))
                        for p, pt in pins.items()
                        for u, v in ((a, c), (c, a))
                    ):
                        continue
                raise ValueError(("line obstruction", k, a, c, q))
        for q, k in points:
            if k in states and intersects(rect, q):
                raise ValueError(("line on NC", k))
    for r, k in objects + [(bounds(a, c), "wire") for a, c, *_ in lines]:
        if r[0] < 8 or r[1] < 8 or r[2] > w - 8 or r[3] > h - 30 or intersects(r, [w - 430, 0, w, 72]):
            raise ValueError(("page/title", k))
    proof = contacts({z: d}, expected, rails=b.rails)
    for t, n in states.items():
        proof["pinComparison"][physical(t)]["observed"] = n
    for k, p in b.owner.items():
        if k not in d["parts"]:
            continue
        rows = proof["pinComparison"]
        if p not in rows or not any(
            rows[physical(k + "." + q)]["island"] == rows[p]["island"] for q in b.tables[k]
        ):
            raise ValueError(("detached owner", k, p))
    inferred = {row[1] for row in b.warnings if row[0] == "推测归属" and row[1] in d["parts"]}
    if {v["ref"] for v in d["notes"]} != inferred:
        raise ValueError("missing ownership marker")
    for q in d["notes"]:
        if (
            q["owner"] != b.owner[q["ref"]]
            or (q["rect"], q["text"]) not in texts
            or q["ref"] not in q["text"]
            or "推测归属" not in q["text"]
        ):
            raise ValueError(("invalid note", q))
    return proof
