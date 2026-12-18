"""Verify complete production connectivity at board scope, retaining local and anonymous identity."""

from collections import defaultdict

from audit import review
from execute import check_positions
from identity import compare_pages, pinmap
from layout import topology
from live import Session, dump, read


def package_index(specs):
    """Across pages a repeated physical ref must name disjoint, explicit symbol units."""
    from unit_view import index, physical

    pads = defaultdict(set)
    units = defaultdict(set)
    identities = {}
    for spec in specs:
        if spec.get("instances"):
            index(spec)
        for c in spec["connectivity"]["components"]:
            key = c["ref"]
            r = physical(spec, key)
            unit = spec.get("instances", {}).get(key, {}).get("unit")
            dev = c["device"]
            identity = (
                dev["deviceUuid"],
                dev["libraryUuid"],
                c["footprint"],
                spec.get("properties", {}).get(key, {}).get("Value"),
            )
            nums = [p["number"] for p in c["pins"]]
            if (
                (units[r] and (not unit or None in units[r]))
                or unit in units[r]
                or identities.setdefault(r, identity) != identity
                or pads[r].intersection(nums)
                or len(set(nums)) != len(nums)
            ):
                raise ValueError(("unresolved board identity", r, unit))
            units[r].add(unit)
            pads[r].update(nums)
    return pads


def pages_for(root):
    """Resolve a board manifest without trusting page paths or sharing anonymous names."""
    manifest = read(root / "board.json")
    pages = []
    project = None
    specs = []
    if not manifest.get("pages") or len(set(manifest["pages"].values())) != len(manifest["pages"]):
        raise ValueError("missing or duplicate board pages")
    for name, uuid in manifest["pages"].items():
        path = (root / name).resolve()
        if path.parent != root.resolve() or path.name != name:
            raise ValueError("page must be a direct project subfolder")
        s = Session(path)
        s.guard()
        if project is None:
            project = s.project
        if s.doc != uuid or s.project != project or s.spec["board"] != manifest:
            raise ValueError(("board binding", name))
        from unit_view import index

        if s.spec.get("instances"):
            index(s.spec)
        keys = [c["ref"] for c in s.ir["components"]]
        if len(set(keys)) != len(keys):
            raise ValueError("duplicate solver identity")
        specs.append(s.spec)
        pages.append(path)
    package_index(specs)
    return pages


def reconcile(specs, raw, pages):
    from unit_view import physical

    bindings = {
        (k, c["designator"]): c
        for k, d in pages.items()
        for c in d["components"]
        if c["componentType"] == "part"
    }
    observed = {}
    errors = []
    expected = defaultdict(set)
    actual = defaultdict(set)
    count = 0
    for c in raw["components"].values():
        r = c["props"]["Designator"]
        if r in observed:
            errors.append(["duplicate manufacturing reference", r])
        observed[r] = c
    refs = set()
    try:
        families = package_index(specs.values())
    except ValueError as exc:
        return dict(parts=0, pins=0, nets=0, anonymous=0, errors=[["board ref collision", str(exc)]])
    for key, spec in specs.items():
        ir = spec["connectivity"]
        nets = topology(spec)
        if raw["projectId"] != ir["projectId"]:
            raise ValueError("wrong board project")
        for c in ir["components"]:
            r = c["ref"]
            physical_ref = physical(spec, r)
            refs.add(physical_ref)
            if physical_ref not in observed:
                errors.append(["missing", physical_ref])
                continue
            source = observed[physical_ref]
            props = source["props"]
            live = bindings[key, r]
            if (
                live["device"]["uuid"] != c["device"]["deviceUuid"]
                or live["device"]["libraryUuid"] != c["device"]["libraryUuid"]
                or live["footprint"]["name"] != c["footprint"]
            ):
                errors.append(["library", r])
            for field, value in [
                ("Device", live.get("placedDevice", live["device"])["uuid"]),
                ("Supplier Part", spec["intent"]["lcsc"][r]),
                ("Manufacturer Part", c["device"]["name"]),
            ]:
                # Uncatalogued assets use a verified device + library + footprint.
                # A missing optional supplier field is serialized as either null or "".
                if (props.get(field) or None) != (value or None):
                    errors.append(["identity", r, field, value, props.get(field)])
            value = spec["properties"][r].get("Value")
            if value and props.get("Value") != value:
                errors.append(["parameter", r, value, props.get("Value")])
            pins = pinmap(source)
            if set(pins) != families.get(physical_ref, {t["number"] for t in c["pins"]}):
                errors.append(["pad inventory", r])
                continue
            for p in c["pins"]:
                k = c["id"] + "." + p["number"]
                name, n = pins[p["number"]]
                count += 1
                if name != p["name"]:
                    errors.append(["pin name", k, name, p["name"]])
                wanted = nets.get(k)
                if not wanted:
                    if n:
                        errors.append(["connected open", k])
                    continue
                logical = (key, wanted) if wanted.startswith("$") else ("board", wanted)
                terminal = (physical_ref, p["number"])
                expected[logical].add(terminal)
                actual[n].add(terminal)
                if not n or (logical[0] == "board" and n != wanted):
                    errors.append(["net", k, wanted, n])
    if set(observed) != refs:
        errors.append(["extra parts", sorted(set(observed) - refs)])
    for k, group in expected.items():
        if group not in actual.values():
            errors.append(["wrong partition", k, sorted(group)])
    return {
        "parts": len(refs),
        "pins": count,
        "nets": len(expected),
        "anonymous": sum(n.startswith("$") for z, n in expected),
        "errors": errors,
    }


def verify_board(s, data, raw):
    pages = {}
    specs = {}
    errors = []
    for name, uuid in s.spec["board"]["pages"].items():
        if uuid == s.doc:
            pages[name] = data
            specs[name] = s.spec
            continue
        other = Session(s.root.parent / name)
        other.guard()
        if other.doc != uuid or other.project != s.project or other.spec["board"] != s.spec["board"]:
            raise ValueError("foreign sheet")
        # --page reverts to the previous active sheet. Store this read with the running audit.
        other.log = s.log / ("peer-" + name)
        snapshot = other.run(
            "sch",
            "list",
            "--include-pins",
            "--include-bbox",
            "--include-wires",
            "--include-device-identity",
            "--include-page-primitives",
            "--page",
            uuid,
        )
        from unit_view import symbol_view

        snapshot = symbol_view(other.spec, snapshot)
        plan = read(other.root / "output/drawing.json")
        check_positions(other, snapshot, plan)
        peer = review(other.spec, plan, snapshot)
        if peer["errors"]:
            errors.append(["peer", name, peer["errors"]])
        pages[name] = snapshot
        specs[name] = other.spec
    from unit_view import native_view

    comparison = compare_pages({k: native_view(d) for k, d in pages.items()}, raw)
    dump(s.log / "identity.json", comparison)
    report = reconcile(specs, raw, pages)
    report["errors"] += errors + comparison["errors"]
    return report
