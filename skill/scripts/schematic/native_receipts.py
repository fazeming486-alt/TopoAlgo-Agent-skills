"""Electrical evidence from raw, post-wiring receipts. No host access or editing."""

from collections import Counter

from audit import covered, edges, native_lines, scene
from audit8 import validate
from identity import pinmap


def check_partition(expected, seen):
    # Anonymous IDs may change, but all terminal equivalence classes must be preserved.
    if expected.keys() != seen.keys():
        raise ValueError(("pin inventory mismatch", sorted(expected.keys() ^ seen.keys())[:12]))
    forward = {}
    backward = {}
    for p, n in expected.items():
        a = seen[p]
        if n in ("!NC", "!OPEN"):
            if a not in ("", None):
                raise ValueError(("connected unused terminal", p, a))
            continue
        if not isinstance(a, str) or not a.strip() or (not n.startswith("$") and a != n):
            raise ValueError(("net", p, n, a))
        if forward.setdefault(n, a) != a or backward.setdefault(a, n) != n:
            raise ValueError(("split or joined net", p, n, a))
    return len(forward)


def page_check(b, z, d, raw):
    # The caller checks the binding, complete placement, physical pins, and NC before this.
    result = raw["result"]
    if result.get("pinNetsAvailable") is not True:
        raise ValueError("missing pin nets")
    actual = native_lines(result)
    planned = edges(d)
    for left, right, label in ((planned, actual, "missing"), (actual, planned, "extra")):
        for a, c, *_ in left:
            if a[0] != c[0] and a[1] != c[1] or not covered(a, c, right):
                raise ValueError((label + " wire span", z, a, c))
    expected = validate(b, z, d)
    target = {q: t["target"] for q, t in expected["pinComparison"].items()}
    seen = {
        c["designator"] + "." + p["pinNumber"]: p["net"]
        for c in result["components"]
        if c["componentType"] == "part"
        for p in c["pins"]
    }
    check_partition(target, seen)
    # Native IDs may merge or split collinear wires. Require every physical island,
    # not merely coverage or equivalence after resolving equal labels.
    want = Counter((tuple(v["pins"]), v["visible"]) for v in expected["physicalIslands"])
    got = Counter()
    for g in scene(result):
        if not g["pins"] or g["markers"] or len(g["labels"]) > 1:
            raise ValueError(("unexpected wire island", z, g["pins"], g["labels"]))
        expected_net = seen[g["pins"][0]]
        if any(n and n != expected_net for _, _, _, n in g["wires"]):
            raise ValueError(("wire versus pin net", z, g["pins"]))
        label = g["labels"][0][0] if g["labels"] else None
        got[tuple(sorted(g["pins"])), label] += 1
    if want != got:
        raise ValueError(
            ("islands or visible names", z, list((want - got).keys())[:3], list((got - want).keys())[:3])
        )
    return seen


def board_check(b, project, enet, seen):
    if enet["projectId"] != project:
        raise ValueError("foreign manufacturing netlist")
    fab = {}
    refs = set()
    for c in enet["components"].values():
        meta = c["props"]
        k = meta["Designator"]
        if k in refs or k not in b.card:
            raise ValueError(("duplicate or unknown physical reference", k))
        refs.add(k)
        card = b.card[k]
        for prop, key in [
            ("Device", "deviceUuid"),
            ("Footprint", "footprintUuid"),
            ("Value", "value"),
            ("Supplier Part", "rawSupplier"),
        ]:
            if (meta.get(prop) or "") != (
                card.get(key, card.get("supplier") if key == "rawSupplier" else "") or ""
            ):
                raise ValueError(("manufacturer identity", k, prop))
        names = {p["pinNumber"]: p["pinName"] for p in b.units[k]["pins"]}
        for num, (name, net) in pinmap(c).items():
            if names.get(num) != name:
                raise ValueError(("manufacturer pad", k, num, name))
            fab[k + "." + num] = net
    counts = [check_partition(b.expected, table) for table in [seen, fab]]
    return dict(
        parts=len(refs),
        pins=len(fab),
        pageNets=counts[0],
        manufacturingNets=counts[1],
        coverage="archived electrical and wire geometry only",
        liveVerified=False,
    )
