"""Layout-free circuit decomposition and independent pin-partition witnesses."""

from collections import Counter, defaultdict

from layout import topology


def decompose(spec):
    """Do not use labels or ref prefixes as device types. Preserve terminal ownership."""
    ir = spec["connectivity"]
    nets = topology(spec)
    domains = set(spec["intent"]["rails"])
    vertices = {}
    fan = defaultdict(list)
    names = {}
    component = {}
    for c in ir["components"]:
        k = c["id"]
        if k in vertices:
            raise ValueError(("duplicate unit", k))
        vertices[k] = {}
        for p in c["pins"]:
            pin = k + "." + p["number"]
            if pin in names:
                raise ValueError(("duplicate pin", pin))
            name = p["name"]
            names[pin] = name
            component[pin] = k
            if p.get("noConnected") and pin in nets:
                raise ValueError(("wired NC", pin))
            if pin in nets:
                n = nets[pin]
                fan[n].append(pin)
                vertices[k][pin] = n
    if nets.keys() - names.keys():
        raise ValueError("unknown endpoints")
    banks = defaultdict(list)
    shunts = defaultdict(list)
    nodes = defaultdict(set)
    pairs = defaultdict(list)
    active = {}
    for r, pins in vertices.items():
        named = {names[p]: p for p in pins}
        if set(named) == set("BCE") and len(pins) == 3:
            active[r] = named
            if nets[named["E"]] not in domains:
                pairs[nets[named["E"]]].append(r)
        if len(pins) == 2 and len(set(pins.values())) == 2:
            banks[tuple(sorted(pins.values()))].append(r)
            for n in set(pins.values()) & domains:
                shunts[n].append(r)
        for n in set(pins.values()) - domains:
            nodes[n].add(r)
    # Removing rails exposes channels. Never equate disjoint anonymous nodes by their spelling.
    unseen = set(vertices)
    partitions = []
    while unseen:
        seed = min(unseen)
        pending = [seed]
        found = set()
        while pending:
            r = pending.pop()
            if r in found:
                continue
            found.add(r)
            for n in set(vertices[r].values()) - domains:
                pending.extend(nodes[n] - found)
        unseen -= found
        partitions.append(sorted(found))
    # Every parallel run includes exact pin groups to permit independent physical checks.
    return dict(
        channels=partitions,
        transistors=active,
        commonEmitters=[dict(net=n, members=sorted(rs)) for n, rs in pairs.items() if len(rs) > 1],
        parallel=[
            dict(
                endpoints=list(key),
                members=sorted(rs),
                terminals={n: sorted(t for t in fan[n] if component[t] in rs) for n in key},
            )
            for key, rs in sorted(banks.items())
            if len(rs) > 1
        ],
        shunts=dict(shunts),
        fanout={n: sorted(p) for n, p in fan.items() if len(p) > 2},
    )


def witness(origins, pages):
    """Compare the ORIGINAL pin partitions through a bijection, never just part counts."""
    source = defaultdict(set)
    actual = defaultdict(set)
    mapping = {}
    errors = []
    seen = set()
    for row in origins:
        a = (row["source"], row["pin"])
        b = (row["target"], row["terminal"])
        if b in mapping or a in seen:
            raise ValueError(("non-bijective mapping", a, b))
        mapping[b] = row
        seen.add(a)
        if row["net"]:
            source[row["net"]].add(a)
    matched = set()
    for page, data in pages.items():
        for part in data["components"]:
            if part["componentType"] != "part":
                continue
            for pin in part["pins"]:
                key = part["designator"], pin["pinNumber"]
                if key not in mapping or key in matched:
                    errors.append(["extra-or-duplicate", key])
                    continue
                matched.add(key)
                expected = mapping[key]
                n = pin.get("net")
                if pin.get("netAmbiguous") or pin.get("netUnresolved") or n is None:
                    errors.append(["unresolved", key])
                if pin.get("noConnected") != expected["nc"] or bool(n) != bool(expected["net"]):
                    errors.append(["connection-state", key])
                if not n:
                    continue
                if not (expected["net"] or "").startswith("$") and n != expected["net"]:
                    errors.append(["global-net", key, expected["net"], n])
                actual[(page if n.startswith("$") else "", n)].add((expected["source"], expected["pin"]))
    if missing := mapping.keys() - matched:
        errors.append(["missing", sorted(missing)])
    groups = lambda t: Counter(tuple(sorted(v)) for v in t.values())
    if groups(source) != groups(actual):
        errors.append(
            [
                "partitions",
                list((groups(source) - groups(actual)).keys()),
                list((groups(actual) - groups(source)).keys()),
            ]
        )
    return dict(
        originalPhysical=len({r for r, p in seen}),
        targetPhysical=len({r for r, p in matched}),
        pins=len(matched),
        networks=len(source),
        anonymous=sum(n.startswith("$") for n in source),
        nc=sum(int(t["nc"]) for t in origins),
        errors=errors,
    )
