"""Apply only deltas against a freshly observed design. Never replay on failure."""

import json

from layout import on, segments, topology
from live import dump, read


def inventory(s, d):
    parts = {c["designator"]: c for c in d["components"] if c["componentType"] == "part"}
    if len(parts) != len(s.ir["components"]) or len(parts) != sum(
        c["componentType"] == "part" for c in d["components"]
    ):
        raise ValueError("inventory")
    for c in s.ir["components"]:
        a = parts[c["ref"]]
        if (a.get("supplierId") or None) != (s.spec["intent"]["lcsc"][c["ref"]] or None):
            raise ValueError(c["ref"])
        if a["device"]["uuid"] != c["device"]["deviceUuid"] and len(a["device"]["uuid"]) == 32:
            raise ValueError(c["ref"])
        if sorted((p["number"], p["name"]) for p in c["pins"]) != sorted(
            (p["pinNumber"], p["pinName"]) for p in a["pins"]
        ):
            raise ValueError("pins " + c["ref"])
    return parts


def nc_marks(s, plan, zone=None):
    d = s.observe()
    parts = check_positions(s, d, plan)
    for part in s.ir["components"]:
        c = parts[part["ref"]]
        wanted = {p["number"] for p in part["pins"] if p.get("noConnected")}
        have = {p["pinNumber"] for p in c["pins"] if p.get("noConnected")}
        if have - wanted:
            raise ValueError(("unexpected NC", part["ref"]))
        add = wanted - have
        if zone and plan["parts"][part["id"]]["zone"] != zone and add:
            raise ValueError("NC outside selection")
        if any(p["net"] for p in c["pins"] if p["pinNumber"] in add):
            raise ValueError("wired NC")
        if add and part["ref"] in s.spec.get("instances", {}):
            raise ValueError("native multipart NC requires unambiguous unit addressing")
        if add:
            s.run(
                "sch", "no-connect", "--designator", part["ref"], "--pin", ",".join(sorted(add)), write=True
            )
    return s.observe()


def position(s, plan, zone=None):
    d = s.observe(identity=True)
    parts = inventory(s, d)
    for key, p in plan["parts"].items():
        c = parts[p["ref"]]
        flip = bool(c.get("mirror")) != bool(p.get("mirror"))
        if not flip and all(c[k] == p[k] for k in ("x", "y", "rotation")):
            continue
        if zone and p["zone"] != zone:
            raise ValueError("unselected zone changed " + key)
        if any(
            on((t["x"], t["y"]), (w["x0"], w["y0"]), (w["x1"], w["y1"]))
            for w in d["wires"]
            for t in c["pins"]
        ):
            raise ValueError("wired " + key)
        print("place", key, flush=True)
        s.run(
            "sch",
            "modify",
            "--id",
            c["primitiveId"],
            "--patch",
            json.dumps(dict(x=p["x"], y=p["y"], rotation=p["rotation"], mirror=bool(p.get("mirror")))),
            write=True,
        )
    # A migrated symbol can carry the correct catalogue identity but omit the explicit parameter.
    # Never silently replace a different populated field or change the part selection.
    for key, p in plan["parts"].items():
        if zone and p["zone"] != zone:
            continue
        ref = p["ref"]
        expected = s.spec.get("properties", {}).get(ref, {}).get("Value")
        if not expected:
            continue
        c = parts[ref]
        have = c.get("otherProperty", {}).get("Value")
        if have == expected:
            continue
        if have:
            raise ValueError(("conflicting Value", ref, have, expected))
        s.run(
            "sch",
            "modify",
            "--id",
            c["primitiveId"],
            "--patch",
            json.dumps({"otherProperty": {"Value": expected}}),
            write=True,
        )
    d = s.observe("placed.json")
    check_positions(s, d, plan)
    return d


def check_positions(s, d, plan):
    parts = inventory(s, d)
    for key, p in plan["parts"].items():
        c = parts[p["ref"]]
        if bool(c.get("mirror")) != bool(p.get("mirror")):
            raise ValueError(("mirror", key))
        for pin in c["pins"]:
            pid = key + "." + pin["pinNumber"]
            v = [pin[k] for k in ("x", "y", "rotation")]
            if v != list(plan["pins"][pid]):
                raise ValueError((pid, v, plan["pins"][pid]))
    return parts


def attributes(s, plan, transport=None, zone=None):
    d = s.observe()
    parts = check_positions(s, d, plan)
    for key, moves in plan["attrs"].items():
        c = parts[plan["parts"][key]["ref"]]
        if zone and plan["parts"][key]["zone"] != zone:
            continue
        for k, (x, y) in moves.items():
            (a,) = [
                a
                for a in d["pagePrimitives"]["attributes"]
                if a["ParentPrimitiveId"] == c["primitiveId"] and a["Key"] == k
            ]
            if (a["X"], a["Y"]) == (x, y):
                continue
            payload = {
                "projectUuid": s.project,
                "documentUuid": s.doc,
                "primitiveId": a["primitiveId"],
                "expected": a,
                "x": x,
                "y": y,
            }
            if transport:
                transport(
                    "sch_move_attribute",
                    dict(
                        attributeId=a["primitiveId"],
                        parentId=c["primitiveId"],
                        key=k,
                        expectedValue=a["Value"],
                        **{"from": [a["X"], a["Y"]]},
                        x=x,
                        y=y,
                    ),
                )
            else:
                s.run("call", "schematic.attribute.move", "--payload", json.dumps(payload), write=True)
    s.observe("arranged.json")
    s.run("sch", "export-image", "--format", "png", "--out", "output/arranged.png")


from audit import covered, missing, native_lines, review, scene


def batches(s, plan, zone=None, transport=None):
    """Resume by coverage, not by journal line number. Check partial state before more writes."""
    d = s.observe()
    check_positions(s, d, plan)
    text = s.run("call", "schematic.visible_text.bboxes")
    dump(s.log / "text.json", text)
    verdict = review(s.spec, plan, texts=text)
    if verdict["errors"]:
        raise ValueError(verdict["errors"][:5])
    planned = [(a, b) for w in plan["wires"] for a, b in segments(w)]
    for z in plan["frames"]:
        if zone and zone != z:
            continue
        d = s.observe()
        check_positions(s, d, plan)
        seen = native_lines(d)
        if any(not covered(a, b, planned) for a, b, *_ in seen):
            raise ValueError("unplanned geometry")

        def marker(m):
            return (m["x"], m["y"], m["net"], m["rotation"])

        marks = {marker(c) for c in d["components"] if c["componentType"] in ("netflag", "netport")}
        if marks - set(map(marker, plan["marks"])):
            raise ValueError("unexpected marker")
        calls = []
        for w in plan["wires"]:
            if w["zone"] != z:
                continue
            if all(covered(a, b, seen) for a, b in segments(w)):
                continue
            for a, b in segments(w):
                for pts in missing(a, b, seen):
                    calls.append({"type": "wire", "points": pts, "net": w["net"] if w["label"] else None})
        for mark in plan["marks"]:
            if mark["zone"] == z and marker(mark) not in marks:
                calls.append(
                    {
                        "type": mark["kind"],
                        "net": mark["net"],
                        "x": mark["x"],
                        "y": mark["y"],
                        "rotation": mark["rotation"],
                    }
                )
        print(z, len(calls), flush=True)
        for j in range(0, len(calls), 12):
            batch = calls[j : j + 12]
            if transport:
                transport("sch_draw", {"items": batch})
            else:
                for item in batch:
                    if item["type"] == "wire":
                        args = ["sch", "wire", "--points", json.dumps(item["points"])]
                        if item["net"]:
                            args += ["--net", item["net"]]
                    else:
                        args = [
                            "sch",
                            "netflag",
                            "--kind",
                            item["type"],
                            "--net",
                            item["net"],
                            "--x",
                            item["x"],
                            "--y",
                            item["y"],
                            "--rotation",
                            (-item["rotation"]) % 360,
                        ]
                    s.run(*args, write=True)
            d = s.observe()
            now = native_lines(d)
            for item in batch:
                if item["type"] == "wire":
                    if not all(covered(a, b, now) for a, b in segments(item)):
                        raise ValueError(("missing", item))
                elif marker(item) not in {
                    marker(c) for c in d["components"] if c["componentType"] in ("netflag", "netport")
                }:
                    raise ValueError(("flag", item))
            if any(not covered(a, b, planned) for a, b, *_ in now):
                raise ValueError("unexpected host merge")
            print(z, j + len(batch), flush=True)
        groups = scene(d)
        dump(s.log / (z + "-islands.json"), groups)
        verify_zone(s.spec, plan, z, groups)
    return d


def frames(s, plan):
    items = []
    for zone, f in plan["frames"].items():
        x, y, X, Y = f["rect"]
        items.append(
            {
                "id": zone,
                "title": f["title"],
                "rect": {"minX": x, "minY": y, "maxX": X, "maxY": Y},
                "titleX": x + 10,
                "titleY": Y - 8,
                "fontSize": 12,
                "color": "#34566F",
                "lineType": 1,
            }
        )
    filename = s.root / "output/frames.json"
    dump(filename, {"schemaVersion": 1, "documentId": s.doc, "frames": items})
    s.run("sch", "frame", "apply", "--from", filename, write=True, raw=True)
    if s.run("sch", "frame", "check", "--from", filename).get("verified") is not True:
        raise ValueError("frames differ")


def title_block(s, title):
    existing = s.run("sch", "titleblock-get")["titleBlockData"]
    if any(
        existing.get(k, {}).get(field) != v
        for k, value in title["fields"].items()
        for field, v in value.items()
    ):
        s.run("sch", "titleblock", "--data", json.dumps(title["fields"], ensure_ascii=False), write=True)
    d = s.observe()
    (sheet,) = [c for c in d["components"] if c["componentType"] == "sheet"]
    for key, (x, y) in title.get("positions", {}).items():
        (a,) = [
            t
            for t in d["pagePrimitives"]["attributes"]
            if t["Key"] == key and t["ParentPrimitiveId"] == sheet["primitiveId"]
        ]
        if (a["X"], a["Y"]) != (x, y):
            move = {
                "ownerType": "sheet",
                "projectUuid": s.project,
                "documentUuid": s.doc,
                "primitiveId": a["primitiveId"],
                "expected": a,
                "x": x,
                "y": y,
            }
            s.run("call", "schematic.attribute.move", "--payload", json.dumps(move), write=True)


def save_reload(s):
    r = s.run("sch", "save", write=True)
    if r.get("saved") is not True:
        raise RuntimeError(r)
    s.guard()
    receipt = s.run("doc", "reload", s.doc, raw=True)
    if s.doc not in receipt or "reopened" not in receipt:
        raise ValueError("no reload evidence")
    print(receipt[:300], flush=True)
    d = s.observe(identity=True)
    inventory(s, d)
    return d


def verify_zone(spec, plan, z, groups):
    # A host can merge collinear segments leaving an unconnected X with full coverage.
    local = {v["ref"]: k for k, v in plan["parts"].items() if v["zone"] == z}

    def pin(k):
        ref, n = k.rsplit(".", 1)
        if ref in local:
            return local[ref] + "." + n

    nets = topology(spec)
    actual = [{pin(k) for k in g["pins"] if pin(k)} for g in groups]
    actual = [p for p in actual if p]
    from audit import edges, islands

    lines = [a for a in edges(plan) if a[3] == z]
    parents, _ = islands(lines)
    expect = {}
    for k, v in plan["pins"].items():
        if k in nets and k.rsplit(".", 1)[0] in local.values():
            (r,) = {r for r, (a, b, *_) in zip(parents, lines) if on(v[:2], a, b)}
            expect.setdefault(r, set()).add(k)
    if sorted(map(sorted, actual)) != sorted(map(sorted, expect.values())):
        raise ValueError(("wire islands differ", z, actual, list(expect.values())))


def reconcile_flags(s, plan, zone=None):
    """An explicitly requested delta. Only flags with this page's own creation receipts."""
    receipts = {}
    for path in (s.root / "evidence").glob("*/*-netflag.json"):
        item = read(path)
        ctx = item.get("context", {})
        if not item.get("ok") or (ctx.get("projectUuid"), ctx.get("documentUuid")) != (s.project, s.doc):
            continue
        c = item["result"]["component"]
        receipts[c["primitiveId"]] = c

    def stamp(t):
        return t["net"], t["x"], t["y"], t["rotation"]

    d = s.observe(identity=True)
    check_positions(s, d, plan)
    old = []
    target = set(map(stamp, plan["marks"]))
    for c in d["components"]:
        if c["componentType"] not in ("netflag", "netport") or stamp(c) in target:
            continue
        ident = c["primitiveId"]
        if zone:
            x, y, X, Y = plan["frames"][zone]["rect"]
            if not (x < c["x"] < X and y < c["y"] < Y):
                continue
        if ident not in receipts or stamp(receipts[ident]) != stamp(c):
            raise ValueError(("unowned marker", ident))
        if not any(
            t["net"] == c["net"] and abs(t["x"] - c["x"]) + abs(t["y"] - c["y"]) <= 30
            for t in plan["marks"]
        ):
            raise ValueError(("no local replacement", ident))
        old.append(ident)
    if old:
        dump(s.log / "reconcile.json", {"ownedFlags": old})
        s.run("sch", "prim-delete", "--no-cascade", "--ids", ",".join(old), write=True)
        now = s.observe()
        if any(c["primitiveId"] in old for c in now["components"]):
            raise ValueError("marker deletion incomplete")
        if sorted(native_lines(d)) != sorted(native_lines(now)):
            raise ValueError("unexpected wire change")


def moved_wire_delta(prior, plan, lines):
    """Require exact bidirectional coverage, including native segments split at a tee."""
    from audit import covered

    if prior["marks"] != plan["marks"] or prior["frames"] != plan["frames"]:
        return None
    moved = {k for k, p in prior["parts"].items() if plan["parts"].get(k) != p}
    if not moved:
        return None
    old = [w for w in prior["wires"] if w not in plan["wires"]]
    if not old or any(w["label"] for w in old):
        return None
    delta = [s for w in old for s in segments(w)]
    dirty = {k for a, b, n, k in lines if covered(a, b, delta)}
    selected = [(a, b) for a, b, n, k in lines if k in dirty]
    # The editor can merge the return into the unchanged input at a tee.
    # Permit that run only if it is also a planned, unlabelled wire in both versions.
    common = [s for w in prior["wires"] if not w["label"] and w in plan["wires"] for s in segments(w)]
    if not all(covered(a, b, delta + common) for a, b in selected) or not all(
        covered(a, b, selected) for a, b in delta
    ):
        return None
    kept = [(a, b) for a, b, _, k in lines if k not in dirty]
    for p in (prior, plan):
        for term, pt in p["pins"].items():
            if term.rsplit(".", 1)[0] in moved and any(on(pt[:2], a, b) for a, b in kept):
                return None
    return dirty


def replace_affected(s, plan, prior, zone=None):
    """Unwire changed zones only on unframed staged pages, from a matching successful native inventory."""
    from audit import contains, review
    from layout import bounds

    if prior["targetSha256"] != plan["targetSha256"]:
        raise ValueError("different electrical targets")
    d = s.observe(identity=True)
    check_positions(s, d, prior)
    report = review(s.spec, prior, d)
    if report["errors"]:
        # A partial write can only be recovered when the entire live inventory is a strict
        # subset of this verified target. Ownership of each removed primitive is checked below.
        from audit import covered, edges

        if review(s.spec, prior)["errors"] or not all(
            covered(a, b, edges(prior)) for a, b, *_ in native_lines(d)
        ):
            raise ValueError(("previous plan differs", report["errors"][:4]))
        if any(c["componentType"] not in ("sheet", "netflag", "netport", "part") for c in d["components"]):
            raise ValueError("unplanned symbols in partial page")
        stamp = lambda c: (c["net"], c["x"], c["y"], c["rotation"])
        if not {stamp(c) for c in d["components"] if c["componentType"] in ("netflag", "netport")} <= set(
            map(stamp, prior["marks"])
        ):
            raise ValueError("unplanned flags")
        dump(s.log / "partial.json", report)

    def objects(p, z):
        return [
            {k: v for k, v in p["parts"].items() if v["zone"] == z},
            *[[v for v in p[t] if v["zone"] == z] for t in ("wires", "marks")],
        ]

    affected = {z for z in prior["frames"] if objects(prior, z) != objects(plan, z)}
    if zone and affected - {zone}:
        raise ValueError("multiple zones changed")
    if not affected:
        return
    if d["pagePrimitives"]["rectangles"] and plan["frames"] != prior["frames"]:
        raise ValueError("existing frames need a separate update")
    owned = set()
    for suffix in ["wire", "netflag"]:
        for path in (s.root / "evidence").glob("*/*-" + suffix + ".json"):
            receipt = read(path)
            ctx = receipt.get("context", {})
            if not receipt.get("ok") or (ctx.get("projectUuid"), ctx.get("documentUuid")) != (
                s.project,
                s.doc,
            ):
                continue
            result = receipt["result"]
            owned.add(result.get("component", result).get("primitiveId"))

    def belongs(a, b):
        return any(contains(prior["frames"][z]["rect"], bounds(a, b)) for z in affected)

    lines = native_lines(d)
    remove = {k for a, b, n, k in lines if belongs(a, b)}
    if any(k in remove and not belongs(a, b) for a, b, _, k in lines):
        raise ValueError("mixed wire id")
    remove.update(
        c["primitiveId"]
        for c in d["components"]
        if c["componentType"] in ("netflag", "netport") and belongs((c["x"], c["y"]), (c["x"], c["y"]))
    )
    if not report["errors"] and plan["parts"] != prior["parts"]:
        smaller = moved_wire_delta(prior, plan, lines)
        if smaller and smaller <= remove:
            remove = smaller
    # A stationary part inventory permits a smaller delta for changed boundary stubs.
    # Match complete physical runs and flag locations. Never remove the rest of a
    # host-merged wire just because a short segment changed.
    if plan["parts"] == prior["parts"] and not report["errors"]:
        changed = [w for w in prior["wires"] if w not in plan["wires"]]
        delta = {tuple(sorted((a, b))) for w in changed for a, b in segments(w)}
        dirty = {k for a, b, n, k in lines if tuple(sorted((a, b))) in delta}
        unchanged = {
            (m["x"], m["y"], m["net"], m["rotation"]) for m in prior["marks"] if m in plan["marks"]
        }
        footprint = {tuple(sorted((a, b))) for a, b, n, k in lines if k in dirty}
        if footprint == delta and all(k in remove for k in dirty):
            remove = dirty | {
                c["primitiveId"]
                for c in d["components"]
                if c["primitiveId"] in remove
                and c["componentType"] in ("netflag", "netport")
                and (c["x"], c["y"], c["net"], c["rotation"]) not in unchanged
            }
    if remove - owned:
        # A timed-out creation can arrive late. Require a unique delta between consecutive
        # same-page snapshots bracketing precisely that command and an exact live match.
        for path in (s.root / "evidence").glob("*/*-netflag.command.json"):
            seq = int(path.name.split("-")[0])
            before = path.parent / f"{seq - 1:03}-list.json"
            after = path.parent / f"{seq + 1:03}-list.json"
            if not (before.exists() and after.exists()):
                continue
            err = read(path.with_name(path.name.replace(".command", "")))
            if not err.get("result", {}).get("writeStall"):
                continue
            cmd = read(path)
            if cmd[cmd.index("--project") + 1] != s.project or cmd[cmd.index("--doc") + 1] != s.doc:
                continue
            a, b = read(before), read(after)
            if any(t.get("context", {}).get("documentUuid") != s.doc for t in (a, b)):
                continue

            def flagset(data):
                return {
                    c["primitiveId"]: (c["net"], c["x"], c["y"], c["rotation"])
                    for c in data["components"]
                    if c["componentType"] in ("netflag", "netport")
                }

            old, new = flagset(a["result"]), flagset(b["result"])
            if old == new:
                # Host can finish after the timeout recovery snapshot. Only consider the
                # very next observation if no intervening edit was issued in the journal.
                cmds = sorted(t for t in (s.root / "evidence").glob("*/*-*.command.json") if t > after)
                if not cmds or not cmds[0].name.endswith("-list.command.json"):
                    continue
                follow = read(cmds[0].with_name(cmds[0].name.replace(".command", "")))
                if follow.get("context", {}).get("documentUuid") != s.doc:
                    continue
                if follow["result"]["wires"] != b["result"]["wires"]:
                    continue
                new = flagset(follow["result"])
            extra = set(new) - set(old)
            if len(extra) != 1 or not old.items() <= new.items():
                continue
            (ident,) = extra
            expected = (
                cmd[cmd.index("--net") + 1],
                int(cmd[cmd.index("--x") + 1]),
                int(cmd[cmd.index("--y") + 1]),
                (-int(cmd[cmd.index("--rotation") + 1])) % 360,
            )
            if flagset(d).get(ident) == new[ident] == expected:
                owned.add(ident)
                dump(s.log / ("late-" + ident + ".json"), {"source": str(path), "expected": expected})
    if remove - owned:
        raise ValueError(("unknown IDs", sorted(remove - owned)))
    dump(s.log / "replacement.json", {"zones": sorted(affected), "owned": sorted(remove)})
    if remove:
        s.run("sch", "prim-delete", "--no-cascade", "--ids", ",".join(sorted(remove)), write=True)
        now = s.observe()
        check_positions(s, now, prior)
        if any(c["primitiveId"] in remove for c in now["components"]):
            raise ValueError("residual markers")
        if sorted((a, b, k) for a, b, _, k in lines if k not in remove) != sorted(
            (a, b, k) for a, b, _, k in native_lines(now)
        ):
            raise ValueError("unrelated changes")
