"""Vector review, using only newly solved primitives; no images or reference coordinates."""

import json
from html import escape

from audit import edges
from layout import on, rotate
from packing8 import PAPER


def svg(b, z, d):
    w, h = PAPER[d["paper"]]
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 {-h} {w} {h}" width="{w}" height="{h}" font-family="Microsoft YaHei,Arial,sans-serif" fill="#163952"><rect x="0" y="{-h}" width="{w}" height="{h}" fill="#fffefa"/><rect x="7" y="{7 - h}" width="{w - 14}" height="{h - 14}" fill="none" stroke="#9eaea9" stroke-width=".6"/>'
    ]

    def label(x, y, s, size=7, col="#12416a", anchor="start", width=0):
        attrs = (
            f' textLength="{width}" lengthAdjust="spacingAndGlyphs"'
            if width and sum(1 if ord(c) > 255 else 0.64 for c in s) * size > width
            else ""
        )
        out.append(
            f'<text x="{x}" y="{-y + size * 0.35}" font-size="{size}" fill="{col}" text-anchor="{anchor}"{attrs}>{escape(s)}</text>'
        )

    def line(a, b, c, e, col="#9d3037", sw=0.8):
        out.append(f'<path d="M{a} {-b}L{c} {-e}" fill="none" stroke="{col}" stroke-width="{sw}"/>')

    def rect(x, y, X, Y, stroke, fill="none"):
        out.append(
            f'<rect x="{x}" y="{-Y}" width="{X - x}" height="{Y - y}" fill="{fill}" stroke="{stroke}" stroke-width=".78"/>'
        )

    def grp(key, value):
        out.append(f'<g data-{key}="{escape(value)}"><title>{escape(value)}</title>')

    end = lambda: out.append("</g>")
    label(22, h - 21, z + "   /   " + b.pages[z]["title"], 12, width=w - 270)
    label(w - 22, h - 21, "离线绘图   ·   " + d["paper"] + "   /   未实绘", 8, anchor="end")
    rect(w - 412, 7, w - 7, 60, "#9eaea9")
    label(w - 397, 44, b.doc.get("title", "多页原理图"), 11, width=340)
    label(
        w - 397,
        23,
        f"{len(d['parts'])} 个符号    /    {len(d['pins'])} 个端子    ·    原生端子几何    ·    文字尺寸估算",
        8,
        width=350,
    )
    label(w - 25, 41, z, 14, anchor="end")
    for k, pose in d["parts"].items():
        grp("part", k)
        card = b.card[k]
        kind = card["kind"]
        r = pose["bbox"]
        x, y, X, Y = r
        pins = {p["pinNumber"]: p["pinName"] for p in b.units[k]["pins"]}
        ports = [d["pins"][k + "." + p] for p in pins]
        passive = len(ports) == 2 and kind in ("R", "C", "D", "L")
        if passive and kind in ("C", "D"):
            a, q = ports
            if kind == "D" and list(pins.values())[0].upper() == "K":
                a, q = q, a
            dx, dy = rotate(1, 0, q[2])
            cx = (x + X) / 2
            cy = (y + Y) / 2
            out.append(
                f'<g transform="translate({cx},{-cy}) rotate({-q[2]})" stroke="#a5363d" fill="none" stroke-width="1">'
            )
            if kind == "C":
                out.append('<path d="M-2 -8V8 M2 -8V8"/>')
            else:
                out.append('<path d="M-6 -6V6L6 0Z M6 -6V6"/>')
            end()
            gap = 2 if kind == "C" else 6
            line(a[0], a[1], cx - gap * dx, cy - gap * dy)
            line(q[0], q[1], cx + gap * dx, cy + gap * dy)
        else:
            rect(x, y, X, Y, "#a5363d", "#fffaf5")
            for (p, name), (u, v, t) in zip(pins.items(), ports):
                ex, ey = {0: (X, v), 180: (x, v), 90: (u, Y), 270: (u, y)}[t]
                line(u, v, ex, ey)
                if not passive:
                    if t % 180 == 0:
                        s = 1 if t == 0 else -1
                        label(
                            ex - s * 3,
                            v,
                            name,
                            6.2,
                            "#80343c",
                            "end" if s > 0 else "start",
                            max(7, (X - x) / 2 - 6),
                        )
                        label((u + ex) / 2, v + 3.7, p, 5.4, "#3c4351", "middle", max(5, abs(u - ex) - 1))
                    else:
                        label(u, (v + ey) / 2, p, 5, "#3c4351", "middle", 8)
        for p, (u, v, t) in zip(pins, ports):
            term = k + "." + p
            if d["states"].get(term) == "!NC":
                line(u - 2.7, v - 2.7, u + 2.7, v + 2.7, "#18926b")
                line(u - 2.7, v + 2.7, u + 2.7, v - 2.7, "#18926b")
        end()
    lines = edges(d)
    points = {}
    for a, c, n, _ in lines:
        grp("net", n)
        line(*a, *c, "#08745e", 1)
        points[a] = n
        points[c] = n
        end()
    for a, n in points.items():
        if sum(1 if a in (u, v) else 2 for u, v, m, _ in lines if m == n and on(a, u, v)) >= 3:
            out.append(f'<circle cx="{a[0]}" cy="{-a[1]}" r="1.9" fill="#08745e"/>')
    for m in d["texts"]:
        x, y, X, Y = m["bbox"]
        note = m["kind"] == "note"
        grp("net" if m["kind"] == "net" else "part", m["owner"])
        if note:
            rect(x, y, X, Y, "#dc9036", "#fff0d4")
        label(
            (x + X) / 2,
            (y + Y) / 2,
            m["text"],
            6.7 if note else 7,
            "#9a4b00" if note else "#114a81",
            "middle",
            X - x,
        )
        end()
    return "".join(out) + "</svg>"


def index(b, sheets, report, scores, fail, base, variants):
    source = dict(
        title=b.doc.get("title", "多页原理图"),
        status=report["status"],
        inventory=report["inventory"],
        scores=scores,
        variants=variants,
        families={f: v for f, v in b.bus_families.items() if len(v) > 1},
        pages=b.pages,
        assignment=b.members,
        links=b.links,
        owners=b.owner,
        warnings=b.warnings,
        reasons=b.reasons,
        failed=fail,
        parts={
            k: dict(model=b.card[k]["model"], unit=b.units[k]["unit"], pins=b.tables[k], page=b.where[k])
            for k in b.where
        },
        outside=report["boundary"],
        cross=report["crossings"],
        interfaces=report["crossPageLinks"],
        sheets={z: (base / z / "sheet.svg").read_text(encoding="utf8") for z in sheets},
    )
    from pathlib import Path

    html = (Path(__file__).resolve().parents[2] / "assets/folio.html").read_text(encoding="utf8")
    return html.replace("/*PAYLOAD*/", json.dumps(source, ensure_ascii=False).replace("<", r"\u003c"))
