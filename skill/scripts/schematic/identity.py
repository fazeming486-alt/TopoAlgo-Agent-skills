"""Typed symbol/physical-component/instance and manufacturing-netlist comparisons."""

from collections import defaultdict
from pathlib import Path
from zipfile import ZipFile, is_zipfile

from audit import islands, native_lines
from layout import on


def native_images(path):
    path = Path(path)
    if is_zipfile(path):
        with ZipFile(path) as f:
            images = {x.filename: f.read(x) for x in f.infolist() if x.filename.lower().endswith(".png")}
    else:
        images = {path.name: path.read_bytes()}
    if not images or any(not x.startswith(b"\x89PNG\r\n\x1a\n") for x in images.values()):
        raise ValueError("invalid native PNG")
    return images


def multipart_component(pages):
    """A reference is display text. The physical key comes from path and persistent native ID."""
    physical = {}
    refs = {}
    units = set()
    errors = []
    for page, data in pages.items():
        for c in data["components"]:
            if c["componentType"] != "part":
                continue
            ref = c["designator"]
            uid = c.get("uniqueId")
            if not uid:
                errors.append(["missing-physical-id", ref, page])
                continue
            if refs.setdefault(ref, uid) != uid:
                errors.append(["duplicate-reference", ref, page])
            item = physical.setdefault(
                uid,
                {
                    "ref": ref,
                    "device": c["device"]["uuid"],
                    "placed": c.get("placedDevice", c["device"])["uuid"],
                    "pins": {},
                    "symbols": [],
                },
            )
            if item["ref"] != ref or item["device"] != c["device"]["uuid"]:
                errors.append(["ambiguous-unit", ref])
            key = (uid, c.get("subPartName"))
            if key in units:
                errors.append(["duplicate-unit", ref, key])
            units.add(key)
            item["symbols"].append({"page": page, "unit": key[1], "primitive": c["primitiveId"]})
            for t in c["pins"]:
                q = t["pinNumber"]
                if q in item["pins"]:
                    errors.append(["duplicate-pin", ref, q])
                    continue
                if t.get("netAmbiguous") or t.get("netUnresolved") or t["net"] is None:
                    errors.append(["unresolved-pin", ref, q])
                item["pins"][q] = {
                    "name": t["pinName"],
                    "net": t["net"],
                    "nc": t["noConnected"],
                    "unit": key[1],
                    "page": page,
                    "primitive": c["primitiveId"],
                }
    return physical, errors


def pinmap(c):
    items = list(c["pinInfoMap"].values())
    result = {t["number"]: (t["name"], t["net"]) for t in items}
    if len(result) != len(items):
        raise ValueError(("manufacturing pin collision", c["props"]["Designator"]))
    return result


def hierarchy_ports(data):
    lines = native_lines(data)
    ids, _ = islands(lines)

    def at(t):
        pt = (t["x"], t["y"])
        return {i for i, (a, b, *_) in zip(ids, lines) if on(pt, a, b)}

    nets = defaultdict(set)
    for c in data["components"]:
        if c["componentType"] == "part":
            for p in c["pins"]:
                if p["net"]:
                    for i in at(p):
                        nets[i].add(p["net"])
    blocks = {}
    unresolved = []
    for c in data["components"]:
        if c["componentType"] != "block_symbol":
            continue
        ports = {}
        for p in c["pins"]:
            hits = at(p)
            names = set.union(set(), *(nets[i] for i in hits))
            if p["net"]:
                names.add(p["net"])
            contacts = {
                m.get("net")
                for m in data["components"]
                if m["componentType"] in ("netport", "netflag") and (m["x"], m["y"]) == (p["x"], p["y"])
            }
            names.update(contacts)
            if (
                len(names) != 1
                or not (len(hits) == 1 or (not hits and len(contacts) == 1))
                or p.get("netAmbiguous")
                or None in names
                or "" in names
            ):
                unresolved.append([c["designator"], p["pinName"], sorted(names, key=str)])
            if p["pinName"] in ports:
                unresolved.append(["duplicate-port", c["designator"], p["pinName"]])
                continue
            ports[p["pinName"]] = {
                "net": next(iter(names)) if len(names) == 1 else None,
                "source": (
                    "coincident-marker" if contacts else "physical-island" if not p["net"] else "native"
                ),
                "islands": sorted(hits),
            }
        blocks[c["primitiveId"]] = {"ref": c["designator"], "ports": ports}
    return blocks, unresolved


def hierarchical_instance(top, child, manufactured):
    blocks, errors = hierarchy_ports(top)
    child_parts = {c["primitiveId"]: c for c in child["components"] if c["componentType"] == "part"}
    child_ports = {c["net"] for c in child["components"] if c["componentType"] == "netport"}
    groups = defaultdict(dict)
    for uid, c in manufactured.items():
        g = c["props"].get("Group ID")
        if not g:
            continue
        chan = c["props"]["Channel ID"]
        if chan in groups[g]:
            errors.append(["duplicate-channel", g, chan])
        groups[g][chan] = (uid, c)
    output = {}
    for g, entries in groups.items():
        hits = [b for b in blocks if g.endswith(b)]
        if len(hits) != 1:
            errors.append(["unmatched instance", g])
            continue
        block = hits[0]
        instance = blocks[block]
        page = g[: -len(block)]
        ports = instance["ports"]
        mapped = {}
        names = {}
        if set(ports) != child_ports:
            errors.append(["port-inventory", g])
        for k, part in child_parts.items():
            if page + k not in entries:
                errors.append(["channel", g, k])
                continue
            uid, item = entries[page + k]
            pins = pinmap(item)
            if item["props"]["Device"] != part["device"]["uuid"]:
                errors.append(["device", uid])
            if part["designator"] in mapped:
                errors.append(["ambiguous child symbol", g, part["designator"], k])
                continue
            mapped[part["designator"]] = {
                "id": uid,
                "ref": item["props"]["Designator"],
                "unit": part.get("subPartName"),
                "channel": k,
                "pins": {},
            }
            for p in part["pins"]:
                net = p["net"]
                q = p["pinNumber"]
                actual = pins.get(q, (None, None))[1]
                if net is None or p.get("netAmbiguous") or p.get("netUnresolved"):
                    errors.append(["unresolved", g, k, q])
                    continue
                if net in ports:
                    target = ports[net]["net"]
                else:
                    target = page + "I" + block[1:] + "\\" + net
                if actual != target:
                    errors.append(["internal-net", g, k, q, net, target, actual])
                names[net] = actual
                mapped[part["designator"]]["pins"][q] = {"local": net, "final": actual}
            if len(pins) != len(part["pins"]):
                errors.append(["channel pins", uid])
        if len(entries) != len(mapped):
            errors.append(["missing channel", g])
        output[g] = dict(**instance, parts=mapped, bindings=names)
    if len(blocks) != len(output):
        errors.append(["missing instance"])
    return output, errors


def index_symbols(connectivity, instances):
    """Bind unique connectivity component IDs to explicitly supplied instance and unit identity."""
    components = connectivity["components"]
    ids = {c["id"] for c in components}
    if len(ids) != len(components) or ids != set(instances):
        raise ValueError("incomplete symbol bindings")
    keys = set()
    physical = {}
    terminals = {}
    for c in components:
        d = instances[c["id"]]
        if set(d) != {"path", "physical", "unit"} or not all(d.values()):
            raise ValueError(("incomplete physical identity", c["id"]))
        key = d["path"], d["physical"], d["unit"]
        if key in keys:
            raise ValueError(("duplicate unit", key))
        keys.add(key)
        for t in c["pins"]:
            q = t["number"]
            pad = (*key[:2], q)
            if pad in physical:
                raise ValueError(("duplicate physical pad", pad))
            physical[pad] = key
            terminals[(*key, q)] = c["id"] + "." + q
    return terminals


def terminal_index(identity):
    """Key physical evidence by (instance path, physical identity, symbol unit, pad).
    Keep page primitive and original wire name reachable through their source records.
    """
    if identity["errors"]:
        raise ValueError(("unresolved identity", identity["errors"][:2]))
    terms = {}

    def add(path, uid, unit, q, entry):
        key = path, uid, unit, q
        if key in terms:
            raise ValueError(("terminal collision", key))
        terms[key] = entry

    for uid, device in identity["instances"].items():
        for q, p in device["pins"].items():
            add(
                "/",
                uid,
                p["unit"],
                q,
                {
                    "ref": device["ref"],
                    "page": p["page"],
                    "primitive": p["primitive"],
                    "net": p["net"],
                    "nc": p["nc"],
                },
            )
    for path, instance in identity["modules"].items():
        for device in instance["parts"].values():
            for q, p in device["pins"].items():
                add(
                    path,
                    device["id"],
                    device["unit"],
                    q,
                    {
                        "ref": device["ref"],
                        "primitive": device["channel"],
                        "net": p["final"],
                        "local": p["local"],
                    },
                )
    if len(terms) != identity["counts"]["pins"]:
        raise ValueError("incomplete terminal index")
    return terms


def compare_pages(pages, netlist, definition=None):
    raw = netlist["components"]
    items, errors = multipart_component(pages)
    actual = {k: c for k, c in raw.items() if not c["props"].get("Group ID")}
    for uid, p in items.items():
        if uid not in actual:
            errors.append(["unknown identity", uid, p["ref"]])
            continue
        c = actual[uid]
        t = pinmap(c)
        if c["props"]["Designator"] != p["ref"] or c["props"]["Device"] != p["placed"]:
            errors.append(["identity", uid])
        if {q: v["net"] for q, v in p["pins"].items()} != {q: v[1] for q, v in t.items()}:
            errors.append(["pin-map", p["ref"]])
    if set(actual) != set(items):
        errors.append(["manufacturing-inventory", sorted(set(actual) - set(items))])
    hierarchy = {}
    if definition is not None:
        hierarchy, errs = hierarchical_instance(next(iter(pages.values())), definition, raw)
        errors.extend(errs)
    elif len(actual) != len(raw):
        errors.append(["unknown-hierarchy"])
    bridges = []
    for key, d in pages.items():
        for c in d["components"]:
            if c["componentType"] == "short_symbol":
                bridges.append(
                    {
                        "page": key,
                        "id": c["primitiveId"],
                        "sides": [
                            [
                                w["net"]
                                for w in d["wires"]
                                if on((p["x"], p["y"]), (w["x0"], w["y0"]), (w["x1"], w["y1"]))
                            ]
                            for p in c["pins"]
                        ],
                    }
                )
    return {
        "instances": items,
        "modules": hierarchy,
        "shorts": bridges,
        "errors": errors,
        "counts": {
            "physical": len(raw),
            "pins": sum(len(pinmap(c)) for c in raw.values()),
            "units": sum(len(p["symbols"]) for p in items.values()),
            "zeroSegments": sum(
                sum((w["x0"], w["y0"]) == (w["x1"], w["y1"]) for w in d["wires"])
                for d in [*pages.values(), *([definition] if definition else [])]
            ),
        },
    }
