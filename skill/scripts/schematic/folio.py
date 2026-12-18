"""Board workflow. Only the inputs, normalized unit cards and declared anchors enter allocation."""

import json
from hashlib import sha256

from allocation8 import Board, exact, physical, ref
from audit8 import validate
from catalogue import load
from circuit import Issue
from live import dump, read
from packing8 import plan
from proof8 import contacts, export


def example():
    return dict(
        title="两页控制接口",
        rails=["VCC", "GND"],
        parts={"R1": ["C25804", "VCC", "EN"], "C1": ["C30926", "EN", "GND"]},
        pages=[dict(id="ctrl", title="控制", cores=["R1"]), dict(id="port", title="接口", cores=["C1"])],
    )


def compile_board(root):
    from offline import unique

    doc = json.loads((root / "circuit.json").read_bytes(), object_pairs_hook=unique)
    cards = load(root)
    missing = sorted({v[0] for v in doc["parts"].values() if v[0] not in cards})
    if missing:
        dump(
            root / "missing.json",
            dict(need=missing, fields=["identity", "body", "pins", "text metrics", "native unit"]),
        )
    return Board(doc, cards)


def _is_zone_drawing(d):
    return isinstance(d, dict) and ("frames" in d or "flags" in d or "ports" in d or "candidate" in d)


def _zone_drawing_to_proof(b, z, d):
    """Build a proof8-compatible projection of an automatic/zones page drawing."""
    from audit import edges, islands
    from dense8 import pose
    from layout import on

    pins = {}
    states = {}
    unit_map = d.get("unitMap") or {}
    mapped_parts = {}
    for k, v in d["parts"].items():
        bk = unit_map.get(k, k.replace("__", "@") if "__" in k else k)
        mapped_parts[bk] = v
        u = b.units[bk]
        _body, unit = pose(u, v["x"], v["y"], v.get("rotation", 0))
        for num, p in unit.items():
            key = bk + "." + num
            pins[key] = p
            n = b.tables[bk][num]
            if n.startswith("!"):
                states[key] = n

    # Deduplicate visible net markers per wire island so proof8.contacts sees at most one label per island.
    lines = edges(d)
    ids, _xx = islands(lines)

    def touch(pt):
        return {i for i, (a, b_pt, *_) in zip(ids, lines) if on(pt, a, b_pt)}

    seen_island = {}
    clean_wires = []
    for w in d.get("wires", []):
        w2 = dict(w)
        if w2.get("label") and w2.get("net"):
            owners = touch(w2["points"][0])
            if len(owners) == 1:
                isl = next(iter(owners))
                if isl in seen_island:
                    w2["label"] = False
                else:
                    seen_island[isl] = w2["net"]
        clean_wires.append(w2)

    clean_marks = []
    for m in list(d.get("marks", [])) + list(d.get("flags", [])) + list(d.get("ports", [])):
        net = m.get("net")
        if not net or net.startswith(("$", "!")):
            continue
        pt = (m["x"], m["y"])
        owners = touch(pt)
        if len(owners) == 1:
            isl = next(iter(owners))
            if isl in seen_island:
                continue
            seen_island[isl] = net
            clean_marks.append(dict(x=m["x"], y=m["y"], net=net, kind=m.get("kind", "name")))

    return dict(
        paper=d.get("paper", "A4"),
        parts=mapped_parts,
        pins=pins,
        states=states,
        wires=clean_wires,
        marks=clean_marks,
    )


def _solve_zone_page(b, z, dest, cards):
    """Solve a multi-page board sheet using the modern automatic/recognize/motifs zone engine."""
    import contextlib
    import io

    from automatic import plan_auto, prepared_inputs
    from catalogue import number_key
    from circuit import compile_circuit
    from offline import verify
    from recognize import recognize
    from sheet_preview import render

    pg = b.pages[z]
    page_members = set(b.members[z])
    page_refs = sorted({ref(k) for k in page_members}, key=number_key)
    paper = pg.get("paper", b.doc.get("paper", "A4"))
    if paper == "auto":
        paper = "A4"

    page_nets = set()
    for k in page_members:
        page_nets.update(n for n in b.by[k] if not n.startswith("!"))

    cross_signals = {n for n, pages in b.links.items() if z in pages and n not in b.rails}
    zone_nets = {}
    for zt, zm in pg["zones"].items():
        zn = set()
        for k in zm:
            if k in b.by:
                zn.update(n for n in b.by[k] if not n.startswith(("!", "$")) and n not in b.rails)
        zone_nets[zt] = zn
    intra_cross = {
        n
        for n in page_nets
        if not n.startswith(("!", "$"))
        and n not in b.rails
        and sum(1 for zn in zone_nets.values() if n in zn) >= 2
    }
    ifaces = sorted(
        (set(pg.get("interfaces") or ()) | (set(b.doc.get("interfaces") or ()) & page_nets) | intra_cross)
        - b.rails
    )
    merged_cross = {}
    for src in (b.doc.get("crossPage") or {}, pg.get("crossPage") or {}):
        for n, direction in src.items():
            if n in page_nets and n not in b.rails:
                merged_cross[n] = direction
    for n in sorted(cross_signals):
        merged_cross.setdefault(n, "bi")

    from copy import deepcopy

    page_cards = dict(cards)
    page_parts = {}
    unit_alias = {}
    rev_alias = {}
    for r in page_refs:
        raw_row = b.doc["parts"][r]
        code = raw_row[0]
        card = cards[code]
        units = card["units"]
        if len(units) == 1:
            page_parts[r] = raw_row
            unit_alias[r] = r
            rev_alias[r] = r
            continue
        active_idxs = sorted(int(k.split("@")[1]) for k in page_members if ref(k) == r and "@" in k)
        if not active_idxs:
            active_idxs = list(range(1, len(units) + 1))
        # Materialize each active sub-unit as its own single-unit page-local part
        # (using valid [A-Z]+[1-9][0-9]* keys when multiple units appear on one page)
        # so multi-unit ICs can split freely across pages AND across multiple zones on the same page.
        pin_tbl = raw_row[1] if isinstance(raw_row[1], dict) else {"1": raw_row[1], "2": raw_row[2]}
        used_sub_refs = set(page_refs) | set(page_parts)
        prefix = "".join(ch for ch in r if ch.isalpha()) or "U"
        num_part = int("".join(ch for ch in r if ch.isdigit()) or "1")
        for orig_idx in active_idxs:
            u_card = units[orig_idx - 1]
            if len(active_idxs) == 1:
                sub_ref = r
            else:
                cand_num = num_part * 100 + orig_idx
                while f"{prefix}{cand_num}" in used_sub_refs:
                    cand_num += 1
                sub_ref = f"{prefix}{cand_num}"
                used_sub_refs.add(sub_ref)
            sub_code = f"{code}__page_{z}_{r}_u{orig_idx}"
            sub_card = deepcopy(card)
            sub_card["code"] = sub_code
            sub_card["units"] = [deepcopy(u_card)]
            page_cards[sub_code] = sub_card
            active_pins = {p["pinNumber"] for p in u_card["pins"]}
            page_parts[sub_ref] = [sub_code, {pn: net for pn, net in pin_tbl.items() if pn in active_pins}]
            unit_alias[f"{r}@{orig_idx}"] = sub_ref
            rev_alias[sub_ref] = f"{r}@{orig_idx}"

    page_zones = {
        zt: [unit_alias.get(k, k) for k in zm]
        for zt, zm in pg["zones"].items()
    }

    page_doc = dict(
        title=pg["title"],
        paper=paper,
        rails=[r for r in b.doc["rails"] if r in page_nets],
        zones=page_zones,
        parts=page_parts,
    )
    if "returns" in b.doc:
        rets = [r for r in b.doc["returns"] if r in page_doc["rails"]]
        if rets:
            page_doc["returns"] = rets
    if ifaces:
        page_doc["interfaces"] = ifaces
    if merged_cross:
        page_doc["crossPage"] = merged_cross
    if pg.get("style"):
        page_doc["style"] = pg["style"]
    page_owners = {
        unit_alias.get(k, k): v
        for k, v in {**(b.doc.get("owners") or {}), **(pg.get("owners") or {})}.items()
        if k in page_members
    }
    if page_owners:
        page_doc["owners"] = page_owners

    c = compile_circuit(page_doc, page_cards)
    intent, trace, prepared = recognize(c)
    dump(dest / "circuit.json", c.source)
    dump(dest / "design.json", c.spec)
    dump(dest / "intent.json", intent)
    dump(dest / "analysis.json", c.analysis)
    dump(dest / "recognition.json", trace)
    (dest / "evidence").mkdir(exist_ok=True)
    h = sha256((dest / "design.json").read_bytes()).hexdigest()
    (dest / "evidence/design.sha256").write_text(h, encoding="utf8")
    with contextlib.redirect_stdout(io.StringIO()):
        plan_auto(dest, pick=None, prepared=prepared, cached=c.search)
    drawing = read(dest / "output/drawing.json")
    intent = read(dest / "intent.json")
    prepared_inputs(c.spec, intent, c.geometry, c.sizes, c.shapes)
    stats = verify(c, drawing, intent)
    log = read(dest / "output/candidates.json")
    winner = next(t for t in log["candidates"] if t.get("candidate") == drawing["candidate"])
    for record in trace:
        record["selected"] = winner["methods"][record["zone"]]
    dump(dest / "recognition.json", trace)
    algos = {row["title"]: row["selected"] for row in trace}
    drawing["paper"] = paper
    drawing["algorithms"] = algos
    if any(k != v for k, v in rev_alias.items()):
        drawing["unitMap"] = rev_alias
    svg_text = render(c, drawing, full=True)
    score = [
        int(stats.get("crossings", 0)),
        len(drawing.get("marks", [])) + len(drawing.get("flags", [])) + len(drawing.get("ports", [])),
        0,
        float(stats.get("length", 0.0)),
    ]
    rec = dict(
        policy="zones",
        paper=paper,
        algorithms=algos,
        score=score,
        candidate=drawing["candidate"],
        markReadability=stats["markReadability"],
    )
    return drawing, rec, svg_text


def inventory(b, drawings):
    if not drawings:
        raise ValueError("no successful pages")
    selected = set()
    proof_drawings = {}
    for z, d in drawings.items():
        if _is_zone_drawing(d):
            unit_map = d.get("unitMap") or {}
            mapped_keys = {unit_map.get(k, k.replace("__", "@") if "__" in k else k) for k in d["parts"]}
            if mapped_keys != set(b.members[z]):
                raise ValueError(("symbol inventory", z))
            proof_drawings[z] = _zone_drawing_to_proof(b, z, d)
            selected.update(mapped_keys)
        else:
            validate(b, z, d)
            proof_drawings[z] = d
            selected.update(d["parts"])
    expected = {k: v for k, v in b.expected.items() if b.pins[k] in selected}
    report = contacts(proof_drawings, expected, {ref(k): b.identity[ref(k)] for k in selected}, rails=b.rails)
    for d in proof_drawings.values():
        for term, n in d["states"].items():
            report["pinComparison"][physical(term)]["observed"] = n
    pending = [z for z in b.pages if z not in drawings]
    boundary = {}
    for n, terms in b.allnets.items():
        outside = [q for q in terms if q.rsplit(".", 1)[0] not in selected]
        if outside and len(outside) < len(terms):
            if n.startswith("$"):
                raise ValueError(("anonymous interface", n))
            boundary[n] = sorted(physical(q) for q in outside)
    for n, pages in b.links.items():
        ends = set(pages) & set(drawings)
        if len(ends) > 1 and ends != set(report["crossPageLinks"].get(n, [])):
            raise ValueError(("lost interface", n))
    detail = dict(
        parts=len({ref(k) for k in selected}),
        symbols=len(selected),
        pins=len(expected),
        nets=len(report["electricalNets"]),
        pages=len(drawings),
        nc=list(expected.values()).count("!NC"),
        open=list(expected.values()).count("!OPEN"),
        connected=sum(not n.startswith("!") for n in expected.values()),
        anonymous=sum(n.startswith("$") for n in report["electricalNets"]),
        crossings=len(report["crossings"]),
        islands=len(report["physicalIslands"]),
        boundary=len(boundary),
        crossPage=len(report["crossPageLinks"]),
    )
    status = "offline_pass" if selected == set(b.units) and not b.bridges else "partial_pass"
    warnings = [v for v in b.warnings if v[1] in selected]
    report.update(
        status=status,
        inventory=detail,
        pending=pending,
        excludedSymbols=sorted(set(b.units) - selected),
        boundary=boundary,
        owners={k: v for k, v in b.owner.items() if k in selected},
        warnings=warnings,
        unverifiedBridges=b.bridges,
        geometry={z: {k: d[k] for k in ("parts", "wires", "marks")} for z, d in drawings.items()},
    )
    return report


def hashes(base):
    return {
        p.relative_to(base).as_posix(): sha256(p.read_bytes()).hexdigest()
        for p in sorted(base.rglob("*"))
        if p.is_file()
    }


def verified(root):
    path = root / "result.json"
    exact(path.is_file(), "UNSOLVED", "workspace", "先运行 solve")
    r = read(path)
    b = compile_board(root)
    exact(
        r.get("status") in ("offline_pass", "partial_pass") and b.digest == r.get("source"),
        "STALE",
        "source",
        "输入已变动或求解受阻",
    )
    base = (root / r["run"]).resolve()
    exact(
        base.parent == (root / "runs").resolve() and hashes(base) == r["files"],
        "ARTIFACT",
        "run",
        "已冻结输出发生变化",
    )
    exact(
        b.doc == read(base / "circuit.json") and b.analysis() == read(base / "analysis.json"),
        "TARGET",
        "input",
        "重建的目标或分区不同",
    )
    sheets = {z: read(base / z / "drawing.json") for z in b.pages if (base / z / "drawing.json").exists()}
    report = inventory(b, sheets)
    exact(
        report["inventory"] == r["inventory"]
        and report["status"] == r["status"]
        and r["review"] == r["run"] + "/index.html",
        "PROJECTION",
        "result",
        "重建结果不同",
    )
    return r, report


def dispatch(root, action, a):
    from offline import checked_report, result, run_dir

    if action == "check":
        r, proof = verified(root)
        if a.report or a.compare:
            r.update(export(root, proof, checked_report(a.compare.resolve()) if a.compare else None))
        return {k: v for k, v in r.items() if k != "files"}
    if action not in ("solve", "analyze"):
        raise Issue(
            "OFFLINE_BOARD", "workspace", "多页结果仅用于离线交接", "需先补测器件并另行核验现场页面"
        )
    b = compile_board(root)
    analysis = b.analysis()
    result(root / "analysis.json", analysis)
    if action == "analyze":
        return dict(
            status="analyzed",
            counts=analysis["counts"],
            crossPage=len(analysis["interfaces"]),
            warnings=len(b.warnings),
            path="analysis.json",
        )
    if a.candidate is not None:
        raise ValueError("board mode has no manual candidate index")
    requested = list(b.pages) if not a.pages else [p for v in a.pages for p in v.split(",")]
    exact(
        set(requested) <= b.pages.keys() and len(set(requested)) == len(requested),
        "PAGES",
        "pages",
        "选页无效",
    )
    base = run_dir(root, b.digest)
    path = base.relative_to(root).as_posix()
    dump(base / "circuit.json", b.doc)
    dump(base / "analysis.json", analysis)
    from render8 import index, svg

    sheets = {}
    variants = {}
    fail = {}
    scores = {}
    cards = load(root)
    for z in requested:
        dest = base / z
        dest.mkdir()
        try:
            other = []
            if b.pages[z].get("zones"):
                d, rec, data = _solve_zone_page(b, z, dest, cards)
                dump(dest / "search.json", rec)
                (dest / "sheet.svg").write_text(data, encoding="utf8")
                dump(dest / "drawing.json", d)
                variants[z] = []
                sheets[z] = d
                scores[z] = dict(paper=d["paper"], score=rec["score"], algorithms=rec["algorithms"],
                                 markReadability=rec["markReadability"])
                continue
            d, rec = plan(b, z, other)
            dump(dest / "search.json", rec)
            if not d:
                fail[z] = rec["attempts"][-1]["reason"]
                continue
            data = svg(b, z, d)
            (dest / "sheet.svg").write_text(data, encoding="utf8")
            dump(dest / "drawing.json", d)
            variants[z] = []
            for score, item, idx in other:
                dump(dest / f"option-{idx}.json", item)
                variants[z].append(
                    dict(
                        index=idx, score=score, svg=svg(b, z, item), cross=validate(b, z, item)["crossings"]
                    )
                )
            sheets[z] = d
            scores[z] = dict(paper=d["paper"], score=rec["score"])
        except (ValueError, KeyError, StopIteration, IndexError, AssertionError) as e:
            fail[z] = str(e) or type(e).__name__
            dump(dest / "failure.json", dict(reason=fail[z]))
    if not sheets:
        raise Issue("NO_PAGE", path, str(fail), "查看每页 search.json 和核心、外围连接")
    proof = inventory(b, sheets)
    (base / "index.html").write_text(index(b, sheets, proof, scores, fail, base, variants), encoding="utf8")
    resultData = dict(
        status=proof["status"],
        source=b.digest,
        liveVerified=False,
        run=path,
        review=path + "/index.html",
        inventory=proof["inventory"],
        pages=scores,
        failed=fail,
        pending=proof["pending"],
        warnings=len(proof["warnings"]),
        unverifiedBridges=len(b.bridges),
        analysis=path + "/analysis.json",
        files=hashes(base),
    )
    result(root / "result.json", resultData)
    return {k: v for k, v in resultData.items() if k != "files"}
