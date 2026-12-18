"""Bind native units to solver IDs without changing native receipts or physical designators."""

from collections import defaultdict


def index(spec):
    rows = spec.get("instances", {})
    ids = {c["ref"]: c for c in spec["connectivity"]["components"]}
    if len(ids) != len(spec["connectivity"]["components"]):
        raise ValueError("duplicate solver reference")
    units = {}
    families = defaultdict(set)
    devices = {}
    for key, inst in rows.items():
        ref, unit = inst["physical"], inst["unit"]
        if not ref or not unit or ref in ids or (ref, unit) in units:
            raise ValueError(("ambiguous physical unit", ref, unit))
        part = ids[key]
        dev = part["device"]
        uid = (dev["libraryUuid"], dev["deviceUuid"], part["footprint"])
        if devices.setdefault(ref, uid) != uid:
            raise ValueError(("mixed device", ref))
        units[ref, unit] = key
        for pin in part["pins"]:
            n = pin["number"]
            if n in families[ref]:
                raise ValueError(("duplicate physical pad", ref, n))
            families[ref].add(n)
    return units, dict(families)


def physical(spec, key):
    return spec.get("instances", {}).get(key, {}).get("physical", key)


def symbol_view(spec, data):
    if not spec.get("instances"):
        return data
    aliases, pads = index(spec)
    targets = {
        c["ref"]: {(p["number"], p["name"]) for p in c["pins"]} for c in spec["connectivity"]["components"]
    }
    parts = []
    seen = set()
    uids = {}
    owners = {}
    placed = {}
    for c in data["components"]:
        if c["componentType"] != "part":
            parts.append(c)
            continue
        ref = c["designator"]
        if ref in pads:
            name = c.get("subPartName")
            key = aliases.get((ref, name))
            uid = c.get("uniqueId")
            if not key or not uid or uids.setdefault(ref, uid) != uid or owners.setdefault(uid, ref) != ref:
                raise ValueError(("unresolved unit", ref, name, uid))
            actual = {(pin["pinNumber"], pin["pinName"]) for pin in c["pins"]}
            if len(actual) != len(c["pins"]) or actual != targets[key]:
                raise ValueError(("unit terminal mismatch", key, name))
            identity = (c["symbol"]["uuid"], (c.get("placedDevice") or c["device"])["uuid"])
            if placed.setdefault(ref, identity) != identity:
                raise ValueError(("physical device mismatch", ref))
            c = dict(c, designator=key, physicalRef=ref)
        elif ref in spec["instances"]:
            raise ValueError(("synthetic reference on native page", ref))
        if c["designator"] in seen:
            raise ValueError(("duplicate unit", c["designator"]))
        seen.add(c["designator"])
        parts.append(c)
    return dict(data, components=parts)


def native_view(data):
    return dict(
        data,
        components=[
            dict(c, designator=c["physicalRef"]) if "physicalRef" in c else c for c in data["components"]
        ],
    )


def text_view(spec, measured, metrics):
    if not spec.get("instances"):
        return metrics
    ids = {
        p["primitiveId"]: p["designator"] for p in measured["components"] if p["componentType"] == "part"
    }
    return dict(
        metrics,
        items=[
            dict(t, designator=ids[t["parentId"]]) if t.get("parentId") in ids else t
            for t in metrics["items"]
        ],
    )


def batches(spec, todo, seen, limit=12):
    """All symbols of a physical component must be created in one gateway action."""
    groups = defaultdict(list)
    for c in todo:
        groups[physical(spec, c["ref"])].append(c)
    if set(groups) & {physical(spec, r) for r in seen}:
        raise ValueError("partially placed multi-unit package")
    batch = []
    for group in groups.values():
        if len(group) > limit:
            raise ValueError("too many units for a single batch")
        if len(group) > 1:
            if batch:
                yield batch
            batch = []
            yield group
            continue
        if len(group) + len(batch) > limit:
            yield batch
            batch = []
        batch.extend(group)
    if batch:
        yield batch
