"""Plan a bounded measurement pass and resume only on a matching target."""

from layout import box, intersects
from live import dump
from orthogonal import tick


def slots(parts, limits, obstacles):
    x, y, X, Y = limits
    taken = list(obstacles)
    out = {}
    for c in sorted(parts, key=lambda c: -len(c["pins"])):
        n = len(c["pins"])
        w, h = (75, max(60, 5 * ((n + 1) // 2) + 35)) if n > 8 else (65, 55) if n > 2 else (35, 30)
        for j in range(tick(Y - h - 20), int(y) + h + 14, -10):
            for i in range(tick(x + w + 20), int(X) - w - 14, 10):
                b = (i - w, j - h, i + w, j + h)
                if not any(intersects(b, t, -0.1) for t in taken):
                    out[c["ref"]] = (i, j)
                    taken.append(b)
                    break
            else:
                continue
            break
        else:
            raise ValueError(("measurement capacity", c["ref"], len(out)))
    return out


def stage(s, transport):
    from unit_view import batches, index

    if s.spec.get("instances"):
        index(s.spec)
        if not transport:
            raise ValueError("multipart staging requires MCP sch_place_parts")
    geo = s.run("sch", "sheet-geometry", "--json")
    spec = s.spec["intent"]
    bounds = box(geo["sheet"]["bbox"])
    avoid = [box(x["bbox"]) for x in geo["keepouts"] if x["hard"]]
    if list(bounds) != spec["sheet"] or list(map(list, avoid)) != spec["keepouts"]:
        raise ValueError("foreign frame")
    components = {p["ref"]: p for p in s.ir["components"]}
    if len(components) != len(s.ir["components"]):
        raise ValueError("multipart placement requires subpart-capable transport")
    grid = slots(components.values(), bounds, avoid)

    def check(data):
        seen = set()
        if data["wires"] or any(
            data["pagePrimitives"].get(k) for k in ("rectangles", "texts", "buses", "polygons")
        ):
            raise ValueError("staging requires unconnected page")
        for c in data["components"]:
            if c["componentType"] == "sheet":
                continue
            r = c["designator"]
            if (
                r in seen
                or r not in grid
                or (c["x"], c["y"]) != grid[r]
                or c["device"]["uuid"] != components[r]["device"]["deviceUuid"]
            ):
                raise ValueError(("unexpected staged component", r, c["device"]))
            seen.add(r)
        return seen

    seen = check(s.observe(identity=True))
    todo = [c for r, c in components.items() if r not in seen]
    expected = len(seen)
    for group in batches(s.spec, todo, seen):
        batch = []
        for c in group:
            dev = c["device"]
            r = c["ref"]
            x, y = grid[r]
            print(r, x, y, flush=True)
            if not transport:
                s.run(
                    "sch",
                    "place",
                    "--lib",
                    dev["libraryUuid"],
                    "--uuid",
                    dev["deviceUuid"],
                    "--designator",
                    r,
                    "--x",
                    x,
                    "--y",
                    y,
                    write=True,
                )
            else:
                batch.append(
                    {
                        "ref": r,
                        "device": {"libraryUuid": dev["libraryUuid"], "uuid": dev["deviceUuid"]},
                        "x": x,
                        "y": y,
                    }
                )
                inst = s.spec.get("instances", {}).get(r)
                if inst:
                    batch[-1].update(ref=inst["physical"], subPartName=inst["unit"])
        if batch:
            transport("sch_place_parts", {"parts": batch})
        expected += len(group)
        if len(check(s.observe(identity=True))) != expected:
            raise ValueError("partial placement")
    assert check(s.observe("measured.json", True)) == set(components)
    dump(s.root / "evidence/metrics.json", s.run("call", "schematic.visible_text.bboxes"))
    dump(s.root / "evidence/sheet.json", {"result": geo})
