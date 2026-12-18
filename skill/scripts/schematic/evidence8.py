"""Offline identity import. The only bridge from native evidence to geometry cards."""

import re
from collections import defaultdict

from automatic import signature
from catalogue import load, number_key, snapshot
from circuit import Issue
from geometry import rectangle, shape
from identity import compare_pages
from live import read


def native(directory):
    paths = sorted(directory.glob("*/list.json")) + sorted(directory.glob("supplement/page-*.json"))
    if (directory / "list.json").is_file():
        paths = [directory / "list.json"]
    pages = {}
    uid = None
    for f in paths:
        packet = read(f)
        ctx = packet["context"]
        if not packet.get("ok") or ctx["projectUuid"] != (uid or ctx["projectUuid"]):
            raise ValueError(("foreign measurement", f.name))
        uid = ctx["projectUuid"]
        key = ctx["documentUuid"]
        if key in pages:
            raise ValueError("duplicate page")
        pages[key] = packet["result"]
    if not pages:
        raise ValueError("no native list.json or normalized parts.json")
    fab = directory / "board.enet"
    if fab.exists():
        target = read(fab)
        if target["projectId"] != uid:
            raise ValueError("foreign manufacturing data")
        report = compare_pages(pages, target)
        if report["errors"]:
            raise Issue(
                "IDENTITY",
                "board.enet",
                str(report["errors"][:8]),
                "核查完整页面和制造网表，禁止猜测未解析端子",
            )
    else:
        from identity import multipart_component

        _, errors = multipart_component(pages)
        if errors:
            raise ValueError(errors[:8])
        report = {"shorts": []}
    return pages, report


def import_card(symbols):
    units = []
    signatures = set()
    for c in sorted(symbols, key=lambda v: number_key(v["subPartName"])):
        dev = c["device"]
        sym = c["symbol"]
        foot = c["footprint"]
        if not all(
            (
                dev.get("uuid"),
                dev.get("libraryUuid"),
                foot.get("name"),
                foot.get("uuid"),
                sym.get("uuid"),
                c.get("subPartName"),
                c.get("bbox"),
                c.get("pins"),
            )
        ):
            raise ValueError("incomplete device, symbol or footprint identity")
        signatures.add(
            (dev["uuid"], dev["libraryUuid"], foot["uuid"], foot["name"], c.get("supplierId") or "")
        )
        body, pins = shape(c, 0)
        if len(pins) != len(c["pins"]):
            raise ValueError("duplicate pin in unit")
        unit = dict(
            unit=c["subPartName"],
            symbolUuid=sym["uuid"],
            bbox=rectangle(body),
            pins=[
                dict(
                    pinNumber=q["pinNumber"],
                    pinName=q["pinName"],
                    x=round(pins[q["pinNumber"]][0], 6),
                    y=round(pins[q["pinNumber"]][1], 6),
                    rotation=pins[q["pinNumber"]][2],
                )
                for q in sorted(c["pins"], key=lambda q: number_key(q["pinNumber"]))
            ],
        )
        units.append(unit)
    if len(signatures) != 1:
        raise ValueError("inconsistent physical identity")
    dev, lib, fp, foot, supplier = signatures.pop()
    prop = c.get("otherProperty") or {}
    value = str(prop.get("Value") or "")
    model = str(c.get("manufacturerId") or prop.get("Manufacturer Part") or c["symbol"]["name"] or foot)
    if len(units) > 1:
        model = str(c.get("manufacturerId") or c["symbol"]["name"].rsplit(".", 1)[0])
    for u in units:
        u["nameSize"] = [max(12, 6 * len(value or model)), 10]
    kind = "IC"
    if len(units) == 1 and len(units[0]["pins"]) == 2:
        prefix = re.match("^(R|C|L|D)(?:[0-9]+)$", c["designator"])
        if prefix:
            kind = prefix[1]
        if not prefix and re.match("^(?:CAP-|C[0-9])", foot.upper()):
            kind = "C"
        if not prefix and re.match("^(?:RES-|R[0-9])", foot.upper()):
            kind = "R"
    card = dict(
        model=model,
        libraryUuid=lib,
        deviceUuid=dev,
        footprint=foot,
        footprintUuid=fp,
        units=units,
        kind=kind,
        value=value,
        supplier=supplier if re.fullmatch(r"C[0-9]+", supplier) else None,
        rawSupplier=supplier,
        evidence="native",
        textMetrics="estimated",
        placement="unverified",
    )
    code = "dev-" + signature(card)[:20]
    return code, dict(card, code=code)


def ingest(root, source):
    from offline import result

    cards = load(root)
    local = root / "parts.json"
    existing = read(local)["parts"] if local.exists() else {}
    imported = {}
    rows = {}
    missing = []
    index = {}
    shorts = []
    count = 0
    pack = source if source.is_file() else source / "parts.json"
    if pack.is_file():
        data = read(pack)
        if data["format"] != "schematic.parts/1" or signature(data["parts"]) != data["sha256"]:
            raise ValueError("invalid measurement package")
        for k, card in data["parts"].items():
            if k != card["code"] or not card["units"]:
                raise ValueError(("invalid card", k))
            if k in cards and cards[k] != card:
                k = "dev-" + signature(card)[:20]
                card = dict(card, code=k, supplier=card["code"])
            imported[k] = card
    else:
        pages, proof = native(source)
        grouped = defaultdict(list)
        anon = defaultdict(dict)
        for uid, page in pages.items():
            for c in page["components"]:
                if c["componentType"] != "part":
                    continue
                for p in c["pins"]:
                    if str(p.get("net")).startswith("$"):
                        anon[p["net"]].setdefault(uid, []).append((c["designator"], p["pinNumber"]))
        for uid, page in pages.items():
            for c in page["components"]:
                if c["componentType"] == "part":
                    for p in c["pins"]:
                        if len(anon.get(p["net"], {})) > 1:
                            p["net"] = "$local_" + signature(sorted(anon[p["net"]][uid]))[:18]
                    grouped[c["uniqueId"]].append(c)
        shorts = [s["sides"] for s in proof["shorts"]]
        count = len(pages)
        for group in grouped.values():
            ref = group[0]["designator"]
            try:
                k, card = import_card(group)
            except (ValueError, KeyError, TypeError) as exc:
                missing.append(dict(ref=ref, reason=str(exc)))
                continue
            imported[k] = card
            table = {}
            for c in group:
                for p in c["pins"]:
                    if p["net"] and p["noConnected"]:
                        raise ValueError(("connected NC", ref, p["pinNumber"]))
                    table[p["pinNumber"]] = p["net"] or ("!NC" if p["noConnected"] else "!OPEN")
            rows[ref] = [k, table]
            index[ref] = k
        if not missing:
            result(root / "electrical.json", dict(parts=dict(sorted(rows.items())), shorts=shorts))
    for k, card in imported.items():
        if any(not card.get(t) for t in ("units", "footprint", "deviceUuid", "libraryUuid")):
            raise ValueError(("missing identity", k))
        pins = [p["pinNumber"] for u in card["units"] for p in u["pins"]]
        if not pins or len(pins) != len(set(pins)):
            raise ValueError(("duplicate or absent physical pin", k))
        if k in cards and cards[k] != card:
            raise ValueError(("conflicting evidence", k))
        if k not in cards:
            existing[k] = card
    result(local, snapshot(existing))
    aliases = defaultdict(list)
    for k, c in {**cards, **existing}.items():
        if c.get("supplier", k):
            aliases[c.get("supplier", k)].append(k)
    conflicts = {n: v for n, v in aliases.items() if len(v) > 1}
    out = dict(
        status="blocked" if missing else "imported",
        pages=count,
        cards=len(imported),
        physical=len(index),
        symbols=sum(len(imported[k]["units"]) for k in index.values()),
        pins=sum(len(row[1]) for row in rows.values()),
        conflicts=conflicts,
        missing=missing,
        shorts=len(shorts),
        supplement="supplement.json",
    )
    result(
        root / "supplement.json",
        dict(
            blocking=missing,
            placementChecks=[
                dict(
                    key=k,
                    device=c["deviceUuid"],
                    library=c["libraryUuid"],
                    footprint=c["footprint"],
                    units=[u["unit"] for u in c["units"]],
                    verify=["nativePlacement", "textMetrics"]
                    if c.get("textMetrics") == "estimated"
                    else ["nativePlacement"],
                )
                for k, c in imported.items()
                if c.get("placement") != "verified"
            ],
        ),
    )
    result(root / "import.json", out)
    return out
