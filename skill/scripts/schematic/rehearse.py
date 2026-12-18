"""Preflight a declared whole board without accessing a live EasyEDA session.
The result is deliberately not an executable write queue.
"""

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from audit import compact, edges
from audit8 import validate
from folio import compile_board, inventory
from layout import box, on
from live import dump, read
from native_tiles import search
from proof8 import contacts, export
from render8 import index, svg


def check_scope(b, pages):
    if b.doc.get("scope") or set(b.units) != set(b.where):
        raise ValueError("请提供全板冻结输入，在同一份 pages 上选页")
    if b.bridges:
        raise ValueError("未验证的短接关系不适合本轮实绘预演")
    if not pages or len(pages) != len(set(pages)) or set(pages) - set(b.pages):
        raise ValueError(("缺少功能页或选页重复", pages, sorted(b.pages)))
    for why, k, z in b.warnings:
        if why == "待确认分页" and len(b.tables[k]) > 2:
            raise ValueError(("核心分页缺失，检查完整 pages", k, z))
    if any(len(b.card[k]["units"]) != 1 for z in pages for k in b.members[z]):
        raise ValueError("多分部件暂不进入单符号预演")
    return pages


def issue_count(d):
    return dict(
        offGridPins=sum(bool(x % 5 or y % 5) for x, y, _ in d["pins"].values()),
        offGridVertices=sum(bool(x % 5 or y % 5) for w in d["wires"] for x, y in w["points"]),
        offGridOrigins=sum(bool(q["x"] % 5 or q["y"] % 5) for q in d["parts"].values()),
    )


def lower(b, z, d):
    """Transfer one visible marker per island to the Name of a real wire segment."""
    if any(issue_count(d).values()):
        raise ValueError(("off grid", z, issue_count(d)))
    old = validate(b, z, d)
    compacted = compact(d)
    segments = [
        dict(zone=z, points=[list(p), list(q)], label=False, net=n) for p, q, n, _ in edges(compacted)
    ]
    for mark in d["marks"]:
        pt = [mark["x"], mark["y"]]

        def preference(w):
            a, c = w["points"]
            return (a[1] != c[1], -abs(c[0] - a[0]) - abs(c[1] - a[1]))

        choices = [
            w for w in segments if on(pt, *w["points"]) and w["net"] == mark["net"] and not w["label"]
        ]
        if not choices:
            raise ValueError(("no native segment for name", mark))
        best = min(choices, key=preference)
        if best["points"][-1] == pt:
            best["points"].reverse()
        best["label"] = True
    expected = {q: v["target"] for q, v in old["pinComparison"].items()}
    # Only the --net field on named wires carries a name. Rebuild from the simulated typed payload.
    wire = [dict(points=w["points"], **({"net": w["net"]} if w["label"] else {})) for w in segments]
    reconstructed = [dict(points=w["points"], zone=z, net=w.get("net"), label="net" in w) for w in wire]
    new = contacts({z: dict(d, marks=[], wires=reconstructed)}, expected)

    def islands(report):
        return sorted((v["net"], v["pins"], v["visible"]) for v in report["physicalIslands"])

    if islands(new) != islands(old):
        raise ValueError("native name conversion changed the terminal groups")
    for key in ("electricalNets", "requiredGroups"):
        if old[key] != new[key]:
            raise ValueError(("wire-name conversion", z, key))

    def crosses(report):
        return Counter((tuple(c["point"]), tuple(sorted(c["nets"]))) for c in report["crossings"])

    if crosses(old) != crosses(new):
        raise ValueError("unexpected junction after compaction")
    parts = {}
    nc = defaultdict(list)
    for k, v in d["parts"].items():
        c = b.card[k]
        u = b.units[k]
        if not c.get("footprintUuid") or not u.get("symbolUuid"):
            raise ValueError(("missing physical identity", k))
        parts[k] = dict(
            deviceUuid=c["deviceUuid"],
            libraryUuid=c["libraryUuid"],
            footprintUuid=c["footprintUuid"],
            symbolUuid=u["symbolUuid"],
            unit=u["unit"],
            model=c["model"],
            value=c["value"],
            version=c["code"],
            supplier=c.get("supplier"),
            origin=[v["x"], v["y"]],
            angle=v["rotation"],
            body=v["bbox"],
            pins={p["pinNumber"]: [*d["pins"][k + "." + p["pinNumber"]], p["pinName"]] for p in u["pins"]},
        )
        nc[k] = sorted(q for q, n in b.tables[k].items() if n == "!NC")
    return dict(
        mode="simulation_only",
        page=z,
        paper=d["paper"],
        parts=parts,
        nc={k: v for k, v in nc.items() if v},
        wireSegments=wire,
        estimatedText=d["texts"],
        expected=expected,
        requiresNativeVerification=[
            "library device selection",
            "sheet inner frame and title",
            "unwired placement and physical pins",
            "visible attributes and inference notes",
            "actual wire Name positions",
            "post-merge connectivity",
            "save reload and board netlist",
        ],
        reconstruction={
            "names": sum("net" in w for w in wire),
            "segments": len(wire),
            "beforeCompaction": len(edges(d)),
            "pins": len(expected),
            "nc": sum(map(len, nc.values())),
            "islands": len(new["physicalIslands"]),
            "converted": True,
        },
    )


def measurements(plan, raw, project, doc, window, wired=False):
    """Compare an archived typed sch list at a placement or wiring checkpoint."""
    ctx = raw["context"]
    if (
        raw.get("ok") is not True
        or not project
        or not doc
        or not window
        or (ctx.get("projectUuid"), ctx.get("documentUuid"), raw.get("windowId")) != (project, doc, window)
        or ctx.get("documentType") != "schematic"
    ):
        raise ValueError("wrong placement receipt")
    data = raw["result"]
    if data.get("wiresAvailable") is not True or (not wired and data["wires"]):
        raise ValueError("missing wire evidence or unexpected wiring")
    comps = [c for c in data["components"] if c["componentType"] == "part"]
    if any(c["componentType"] not in ("part", "sheet") for c in data["components"]):
        raise ValueError("unexpected symbol before wiring")
    if Counter(c["designator"] for c in comps) != Counter(plan["parts"].keys()):
        raise ValueError("missing, duplicate or extra designators")
    diff = []
    for c in comps:
        k = c["designator"]
        p = plan["parts"][k]

        def compare(key, want, seen):
            if want != seen:
                diff.append(dict(ref=k, field=key, target=want, observed=seen))

        for key, field in (
            ("device", "deviceUuid"),
            ("symbol", "symbolUuid"),
            ("footprint", "footprintUuid"),
        ):
            compare(field, p[field], c[key]["uuid"])
        compare("library", p["libraryUuid"], c["device"]["libraryUuid"])
        compare("unit", p["unit"], c["subPartName"])
        compare("mirror", False, c["mirror"])
        compare("value", p["value"], str(c["otherProperty"].get("Value") or ""))
        compare("anchor", [*p["origin"], p["angle"]], [c["x"], c["y"], c["rotation"]])
        compare("body", p["body"], list(box(c["bbox"])))
        if c.get("pinsAvailable") is not True or len(c["pins"]) != len(p["pins"]):
            raise ValueError(("pin inventory", k))
        seen = {}
        for t in c["pins"]:
            num = t["pinNumber"]
            nc = wired and num in plan["nc"].get(k, [])
            if (not wired and t.get("net")) or t.get("netAmbiguous") or t["noConnected"] is not nc:
                raise ValueError(("nonblank terminal", k, num))
            seen[num] = [t["x"], t["y"], t["rotation"], t["pinName"]]
        for num in sorted(set(seen) | set(p["pins"])):
            compare("pin." + num, p["pins"].get(num), seen.get(num))
    return diff


def rehearse(source, out, pages=None, receipts=None, properties=None, wired=False, frames=None):
    # Read frozen inputs, never an existing layout as a solution.
    b = compile_board(source)
    chosen = check_scope(b, pages or list(b.pages))
    if out.exists() or source == out or source in out.parents:
        raise ValueError("使用独立且尚不存在的预演目录")
    if wired and (not receipts or set(chosen) != set(b.pages)):
        raise ValueError("布线后整板核验需提供全部页面和原始回执")
    seen = {}
    binding = read(receipts / "binding.json") if receipts else None
    if receipts:
        docs = binding["pages"]
        if (
            binding["source"] != b.digest
            or not set(chosen) <= docs.keys()
            or len(set(docs.values())) != len(docs)
        ):
            raise ValueError("receipt mapping must use this source and distinct native pages")
    geometry = read(frames) if frames else {}
    if not set(geometry) <= set(b.pages):
        raise ValueError("图框映射含未声明页")
    captions = {}
    if properties:
        import re

        cards = {c["code"]: c for c in b.card.values()}
        for code, row in read(properties).items():
            card = cards[code]
            if (
                not row.get("deviceUuid")
                or card["deviceUuid"] != row["deviceUuid"]
                or card["supplier"] != row["supplier"]
            ):
                raise ValueError(("part property mismatch", code))
            m = re.match(r"^([0-9]+(?:[.][0-9]+)?[kKMm]?Ω)(?=[(（ ]|$)", row["LCSC Part Name"])
            if not m or card["value"] or card["kind"] != "R":
                raise ValueError(("not an unambiguous catalog resistance", code))
            captions[code] = dict(row, caption=m.group(1))
    out.mkdir(parents=True)
    scores = {}
    plans = {}
    sheets = {}
    failed = {}
    delta = {}
    dump(out / "analysis.json", b.analysis())
    for z in chosen:
        path = out / z
        path.mkdir()
        try:
            winner, opts = search(b, z, captions, geometry.get(z))
            dump(path / "search.json", opts)
            if not winner:
                raise ValueError("未获得可用图面，见 search.json")
            rank, d = winner
            plan = lower(b, z, d)
            plan["source"] = b.digest
            plan["frameHint"] = geometry.get(z)
            plan["offset"] = d.get("frameOffset")
            plan["displayOnly"] = {
                k: captions[v["version"]] for k, v in plan["parts"].items() if v["version"] in captions
            }
            if receipts:
                raw = read(receipts / z / "list.json")
                delta[z] = measurements(
                    plan, raw, binding["project"], binding["pages"][z], binding["window"], wired
                )
                if wired and not delta[z]:
                    from native_receipts import page_check

                    seen.update(page_check(b, z, d, raw))
            dump(path / "drawing.json", d)
            dump(path / "native-plan.json", plan)
            (path / "sheet.svg").write_text(svg(b, z, d), encoding="utf8")
            scores[z] = dict(paper=d["paper"], score=rank, frameOffset=d.get("frameOffset"))
            plans[z] = plan["reconstruction"]
            sheets[z] = d
        except (ValueError, KeyError, IndexError, StopIteration) as exc:
            failed[z] = str(exc)
    resp = dict(
        status="blocked",
        source=b.digest,
        liveVerified=False,
        writeEnabled=False,
        projections=plans,
        pages=scores,
        failed=failed,
        measurementDiff=delta,
        placementEvidence="archived" if receipts else "absent",
    )
    if sheets:
        report = inventory(b, sheets)
        (out / "index.html").write_text(index(b, sheets, report, scores, failed, out, {}), encoding="utf8")
        export(out, report)
        resp.update(
            status="replan" if any(delta.values()) else "incomplete" if failed else "simulated",
            offline=report["status"],
            inventory=report["inventory"],
            pending=report["pending"],
            boundary=report["boundary"],
            review="index.html",
            warnings=report["warnings"],
        )
    if wired and not failed and not any(delta.values()):
        from native_receipts import board_check

        try:
            resp["wiredComparison"] = board_check(
                b, binding["project"], read(receipts / "board.enet"), seen
            )
            resp["status"] = "receipts_match"
        except (KeyError, ValueError, OSError) as error:
            resp.update(status="blocked", problem=str(error))
    dump(out / "result.json", resp)
    return resp


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf8")
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--pages", nargs="+")
    p.add_argument("--receipts", type=Path)
    p.add_argument("--properties", type=Path)
    p.add_argument("--wired", action="store_true")
    p.add_argument("--frames", type=Path)
    args = p.parse_args()
    try:
        resp = rehearse(
            args.source.resolve(),
            args.out.resolve(),
            args.pages,
            args.receipts,
            args.properties,
            args.wired,
            args.frames,
        )
    except (ValueError, OSError, KeyError, TypeError) as err:
        resp = dict(status="blocked", liveVerified=False, writeEnabled=False, problem=str(err))
    print(json.dumps(resp, ensure_ascii=False, indent=2))
    return 0 if resp["status"] in ("simulated", "receipts_match") else 2


if __name__ == "__main__":
    sys.exit(main())
