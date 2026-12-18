"""Offline part cards. Capture only normalized geometry, physical pin identity and measured text extents."""

import re
from collections import defaultdict
from pathlib import Path

from automatic import signature
from geometry import normalize, rectangle
from live import read
from unit_view import symbol_view, text_view

SKILL = Path(__file__).resolve().parents[2]
LIB = SKILL / "assets" / "parts.json"


def number_key(v):
    return tuple((0, int(x)) if x.isdigit() else (1, x) for x in re.split(r"(\d+)", v))


def collect(root):
    """Extract from a frozen measured page. Never store a page pose, wire, net or reference."""
    from live import Session

    s = Session(root)
    s.guard()
    f = root / "evidence"
    raw = read(f / "measured.json")
    if (raw["context"]["projectUuid"], raw["context"]["documentUuid"]) != (s.project, s.doc):
        raise ValueError("foreign measurement")
    measured = raw["result"]
    if (f / "enclosures.json").exists():
        from enclosure import bind_profiles

        bind_profiles(f, measured)
    parts = symbol_view(s.spec, measured)
    sizes, shapes = normalize(parts, text_view(s.spec, parts, read(f / "metrics.json")))
    rows = {c["designator"]: c for c in parts["components"] if c["componentType"] == "part"}
    groups = defaultdict(list)
    for c in s.ir["components"]:
        k = c["ref"]
        groups[s.spec.get("instances", {}).get(k, {}).get("physical", k)].append(c)
    cards = {}
    for ref, items in groups.items():
        units = []
        package = None
        for item in sorted(items, key=lambda c: c["ref"]):
            k = item["ref"]
            c = rows[k]
            code = s.spec["intent"]["lcsc"][k]
            if not code:
                break
            dev = item["device"]
            if (
                c["supplierId"],
                c["device"]["uuid"],
                c["device"]["libraryUuid"],
                c["footprint"]["name"],
            ) != (code, dev["deviceUuid"], dev["libraryUuid"], item["footprint"]):
                raise ValueError(("unverified part", ref, code))
            identity = dict(
                code=code,
                model=dev["name"],
                footprint=item["footprint"],
                libraryUuid=dev["libraryUuid"],
                deviceUuid=dev["deviceUuid"],
                value=s.spec.get("properties", {}).get(k, {}).get("Value")
                or c.get("otherProperty", {}).get("Value")
                or "",
            )
            if package and identity != package:
                raise ValueError(("ambiguous package", ref))
            package = identity
            body, mapped = shapes[k][0]
            names = {p["pinNumber"]: p["pinName"] for p in c["pins"]}
            if set(names.items()) != {(q["number"], q["name"]) for q in item["pins"]} or len(names) != len(
                c["pins"]
            ):
                raise ValueError(("unverified pins", k))
            pins = [
                dict(pinNumber=n, pinName=names[n], x=mapped[n][0], y=mapped[n][1], rotation=mapped[n][2])
                for n in sorted(mapped, key=number_key)
            ]
            unit = dict(
                unit=c["subPartName"], bbox=rectangle(body), pins=pins, nameSize=list(sizes[k]["Name"])
            )
            if "enclosure" in c:
                unit["enclosure"] = c["enclosure"]
            units.append(unit)
        else:
            prefix = re.sub(r"\d+$", "", ref)
            kind = (
                prefix
                if prefix in {"R", "C", "L", "D"} and len(units) == 1 and len(units[0]["pins"]) == 2
                else "IC"
            )
            card = dict(**package, kind=kind, units=units)
            if code in cards and cards[code] != card:
                raise ValueError(("conflicting measurements", code))
            cards[code] = card
    return cards


def load(root=None):
    cards = {}
    files = [LIB]
    if root and (root / "parts.json").is_file():
        files.append(root / "parts.json")
    for f in files:
        pack = read(f)
        if pack.get("format") != "schematic.parts/1" or pack["sha256"] != signature(pack["parts"]):
            raise ValueError(f"{f.name} 不是有效的器件库快照，请用 learn 重新导出")
        for code, c in pack["parts"].items():
            if c["code"] != code or (code in cards and c != cards[code]):
                raise ValueError(("器件库身份冲突", code))
            if code not in cards:
                cards[code] = c
    return cards


def snapshot(cards):
    return dict(format="schematic.parts/1", sha256=signature(cards), parts=dict(sorted(cards.items())))


def listing(cards, query=""):
    result = []
    for k, c in sorted(cards.items()):
        if (
            query
            and query != c.get("supplier")
            and query.casefold()
            not in " ".join(str(c[t]) for t in ("code", "kind", "value", "model", "footprint")).casefold()
        ):
            continue
        if query in cards and query != k and query != c.get("supplier"):
            continue
        pins = {p["pinNumber"]: p["pinName"] for u in c["units"] for p in u["pins"]}
        item = dict(
            code=k,
            model=c["model"],
            value=c["value"],
            footprint=c["footprint"],
            pins=len(pins),
            units=len(c["units"]),
        )
        if query:
            item.update(
                device=c["deviceUuid"],
                library=c["libraryUuid"],
                supplier=c.get("supplier", k),
                placement=c.get("placement", "unverified"),
                unitMap=[
                    dict(index=i, unit=u["unit"], pins=[p["pinNumber"] for p in u["pins"]])
                    for i, u in enumerate(c["units"], 1)
                ],
            )
            item["pinNames"] = {n: pins[n] for n in sorted(pins, key=number_key)}
        from semantics import pin_semantics

        item["category"] = pin_semantics(c)["category"]
        if query:
            item["semantics"] = pin_semantics(c)
        result.append(item)
    return result
