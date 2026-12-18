"""Compose vetted local solutions into functional sheets. No source drawing or editor access."""

from collections import defaultdict
from copy import deepcopy
from html import escape
from pathlib import Path

from audit import edges, islands, review
from automatic import assemble, signature
from geometry import flag_caption, label_area
from layout import box, on, topology
from live import dump, read
from orthogonal import up
from partition import adaptive_partition


def reconcile(spec, drawings):
    """Rebuild named and anonymous partitions from drawn contacts, ignoring wire.net for plain lines."""
    expected = defaultdict(set)
    nets = topology(spec)
    for pin, n in nets.items():
        expected[n].add(pin)
    wanted = {c["id"] + "." + p["number"] for c in spec["connectivity"]["components"] for p in c["pins"]}
    actual = defaultdict(set)
    seen = set()
    for sheet, p in drawings.items():
        lines = edges(p)
        ids, _ = islands(lines)
        marks = defaultdict(list)

        def at(q):
            return {i for i, (a, b, *_) in zip(ids, lines) if on(q, a, b)}

        for pt, n in [(w["points"][0], w["net"]) for w in p["wires"] if w["label"]] + [
            ((m["x"], m["y"]), m["net"]) for m in p["marks"]
        ]:
            hit = at(pt)
            if len(hit) != 1 or n.startswith("$"):
                raise ValueError(("invalid boundary", sheet, pt, n))
            marks[next(iter(hit))].append(n)
        if any(len(v) != 1 for v in marks.values()):
            raise ValueError(("conflicting or redundant names", sheet))
        used = set()
        for pin, pt in p["pins"].items():
            if pin in seen:
                raise ValueError(("duplicate terminal", pin))
            seen.add(pin)
            hit = at(pt[:2])
            if len(hit) != int(pin in nets):
                raise ValueError(("wrong contact", sheet, pin))
            if hit:
                i = next(iter(hit))
                used.add(i)
                key = marks[i][0] if i in marks else (sheet, i)
                actual[key].add(pin)
        if used != set(ids):
            raise ValueError(("orphan island", sheet))
    if seen != wanted:
        raise ValueError(("inventory", sorted(seen ^ wanted)))
    if sorted(map(sorted, actual.values())) != sorted(map(sorted, expected.values())):
        raise ValueError("physical partitions changed")
    for n, pins in expected.items():
        if not n.startswith("$") and actual.get(n) != pins:
            raise ValueError(("missing or changed network name", n))
    return dict(
        pins=len(seen),
        connected=len(nets),
        nets=len(expected),
        anonymous=sum(n.startswith("$") for n in expected),
        errors=[],
    )


def render(title, spec, p):
    """Footprints here are only symbol envelopes. Keep pin geometry, visible names and native axes."""
    x, y, X, Y = spec["intent"]["sheet"]
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x} {-Y} {X - x} {Y - y}" font-family="Microsoft YaHei,sans-serif"><style>path{{stroke:#138063;fill:none;stroke-width:1}}path:hover{{stroke:#f4603b;stroke-width:3}}</style>'
    ]

    def rect(b, c, fill="none"):
        a, t, r, v = b
        out.append(
            f'<rect x="{a}" y="{-v}" width="{r - a}" height="{v - t}" stroke="{c}" fill="{fill}" stroke-width=".8"/>'
        )

    def text(x, y, s, h=7, angle=0):
        out.append(
            f'<text transform="translate({x},{-y}) rotate({angle})" font-size="{h}" fill="#173950">{escape(s)}</text>'
        )

    rect([x, y, X, Y], "#fff", "#f6faf9")
    for f in p["frames"].values():
        a, b, c, d = f["rect"]
        rect(f["rect"], "#b6ced2", "#fff")
        text(a + 10, d - 16, f["title"], 10)
    for t in p["parts"].values():
        rect(t["bbox"], "#b45036", "#fff6ed")
    for t in p["predicted"]:
        if t["key"] == "Designator":
            a, b, c, d = box(t["bbox"])
            text(a, b + 1, t["designator"])
    lines = edges(p)
    for (a, b), (c, d), n, _ in lines:
        out.append(f'<path d="M{a},{-b} L{c},{-d}"><title>{escape(n)}</title></path>')
    for q in {tuple(t) for line in lines for t in line[:2]}:
        neighbours = set()
        for a, b, _, _ in lines:
            if on(q, a, b):
                for u, v in (a, b):
                    if (u, v) != q:
                        neighbours.add(((u > q[0]) - (u < q[0]), (v > q[1]) - (v < q[1])))
        if len(neighbours) >= 3:
            out.append(f'<circle cx="{q[0]}" cy="{-q[1]}" r="1.8" fill="#138063"/>')
    for w in p["wires"]:
        if w["label"]:
            a, b, c, d = label_area(w)
            text(a, b + 1, w["net"], 7, -90 if w["points"][0][0] == w["points"][1][0] else 0)
    for m in p["marks"]:
        a, b, c, d = flag_caption(m)
        text(a, b + 1, m["net"], 7, -90 if d - b > c - a else 0)
    nets = topology(spec)
    nc = {
        c["id"] + "." + v["number"]
        for c in spec["connectivity"]["components"]
        for v in c["pins"]
        if v.get("noConnected")
    }
    for k, (a, b, angle) in p["pins"].items():
        l, t, r, v = p["parts"][k.rsplit(".", 1)[0]]["bbox"]
        out.append(
            f'<line x1="{a}" y1="{-b}" x2="{min(r, max(l, a))}" y2="{-min(v, max(t, b))}" stroke="#b45036" stroke-width=".75"/>'
        )
        if k in nc:
            out.append(
                f'<path style="stroke:#5686c0" d="M{a - 3},{-b - 3}l6,6m0,-6l-6,6"><title>{escape(k)} NC</title></path>'
            )
            continue
        fill = "#af4930" if k in nets else "#6683c5"
        out.append(
            f'<circle cx="{a}" cy="{-b}" r="1.6" fill="{fill}"><title>{escape(k + "  " + nets.get(k, ""))}</title></circle>'
        )
    text(x + 25, y + 45, title, 17)
    text(x + 25, y + 22, "离线几何预览   ·   方框表示符号本体范围   ·   未经 EDA 实绘与文字实测", 11)
    return "".join(out) + "</svg>"


def compose(folder, pages, sheet, keepouts):
    folder = Path(folder)
    source = read(folder / "terminal-model.json")
    results = read(folder / "local-study.json")
    if results["digest"] != signature(source) or results["failed"]:
        raise ValueError("stale or incomplete local study")
    spec = source["model"]
    blocks = {r: m for m in results["modules"] for r in m["members"]}
    used = set()
    drawings = {}
    checks = {}
    svgs = {}
    for title, entries in pages.items():
        local = deepcopy(spec)
        local["intent"].update(sheet=sheet, keepouts=keepouts)
        choices = {}
        zones = {}
        members = set()
        for seed, caption in entries.items():
            m = blocks[seed]
            z = m["zone"]
            if z in used:
                raise ValueError(("repeated module", seed))
            used.add(z)
            p = read(folder / (z + ".json"))
            if signature(p) != m["planDigest"] or set(p["parts"]) != set(m["members"]):
                raise ValueError(("changed solution", z))
            w, h = m["extent"]
            choices[z] = dict(plan=p, rect=m["rect"], w=max(w, up(len(caption) * 12 + 54)), h=h)
            zones[z] = dict(title=caption)
            local["intent"]["roles"][z] = {r: r for r in m["members"]}
            members.update(m["members"])
        c = local["connectivity"]
        c["components"] = [q for q in c["components"] if q["id"] in members]
        c["connections"] = [q for q in c["connections"] if q["componentId"] in members]
        local["intent"]["pinOwners"] = {
            k: v for k, v in local["intent"]["pinOwners"].items() if k in members
        }
        failed = []
        for _, rects in adaptive_partition(local, choices):
            plan = assemble(choices, rects, zones)
            report = review(local, plan, texts={"items": plan["predicted"]})
            if report["errors"]:
                failed.extend(report["errors"])
                continue
            drawings[title] = plan
            checks[title] = dict(
                parts=len(members), groups=len(choices), crossings=len(report["crossings"]), review=report
            )
            svgs[title] = render(title, local, plan)
            break
        else:
            raise ValueError(("no legal sheet", title, failed[:3]))
    pins = reconcile(spec, drawings)
    dest = folder / "sheets"
    dest.mkdir(exist_ok=True)
    for i, (title, plan) in enumerate(drawings.items(), 1):
        dump(dest / f"page-{i}.json", plan)
        (dest / f"page-{i}.svg").write_text(svgs[title], encoding="utf8")
    proof = dict(
        model=results["digest"],
        scope="offline, estimated text, virtual sheet",
        sheet=sheet,
        keepouts=keepouts,
        pages=checks,
        projection=pins,
    )
    dump(dest / "report.json", proof)
    return proof
