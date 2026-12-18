"""A vector review of the computed sheet. Never import reference drawings."""

from html import escape
from math import copysign

from audit import edges
from enclosure import placed
from geometry import flag_caption, flag_glyph, label_area
from layout import box, on
from orthogonal import move


def section_spans(layout, frames):
    """Keep the headers of stacked rows aligned when a shorter chain is inset."""
    spans = {}

    def extent(node):
        if isinstance(node, str):
            return frames[node]["rect"][::2]
        boxes = [extent(child) for child in next(iter(node.values()))]
        return min(a for a, _ in boxes), max(b for _, b in boxes)

    def visit(node, left, right):
        if isinstance(node, str):
            spans[node] = (left, right)
            return
        axis, children = next(iter(node.items()))
        for i, child in enumerate(children):
            a, b = extent(child)
            visit(
                child,
                left if not i or axis == "column" else a,
                right if i == len(children) - 1 or axis == "column" else b,
            )

    visit(layout, *extent(layout))
    return spans


def render(c, p, full=False):
    left, bottom, right, top = c.spec["intent"]["sheet"]
    if not full:
        frame = [f["rect"] for f in p["frames"].values()]
        left = min(r[0] for r in frame) - 16
        right = max(r[2] for r in frame) + 16
        bottom = min(r[1] for r in frame) - 18
        top = max(r[3] for r in frame) + 52
    red = "#972f31"
    ink = "#193b61"
    green = "#087557"
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{left} {-top} {right - left} {top - bottom}" width="{right - left}" height="{top - bottom}" font-family="Microsoft YaHei, sans-serif"><style>.net:hover path{{stroke:#bd5b1a;stroke-width:2.2}}text{{user-select:text}}</style>'
    ]

    def text(x, y, value, h=7, color=ink, angle=0, anchor="start"):
        out.append(
            f'<text transform="translate({x} {-y}) rotate({angle})" text-anchor="{anchor}" font-size="{h}" fill="{color}">{escape(str(value))}</text>'
        )

    def line(points, color=red, width=1, fill="none", zone=""):
        d = " L".join(f"{x},{-y}" for x, y in points)
        out.append(
            f'<path data-zone="{escape(zone)}" d="M{d}" stroke="{color}" fill="{fill}" stroke-width="{width}"/>'
        )

    def rect(b, color, fill="none", dash="none"):
        x, y, X, Y = b
        out.append(
            f'<rect x="{x}" y="{-Y}" width="{X - x}" height="{Y - y}" fill="{fill}" stroke="{color}" stroke-width=".65" stroke-dasharray="{dash}"/>'
        )

    def caption(area, msg, vertical=False, font=None):
        a, b, r, t = area
        h = font if font is not None else min(
            7,
            (r - a if vertical else t - b) - 0.5,
            (t - b if vertical else r - a) / max(1, sum(0.62 if ord(x) < 256 else 1 for x in msg)),
        )
        if vertical:
            text((a + r) / 2 + h * 0.35, (b + t) / 2, msg, h, angle=-90, anchor="middle")
        else:
            text((a + r) / 2, (b + t) / 2 - h * 0.34, msg, h, anchor="middle")

    rect((left, bottom, right, top), "#e2eceb", "#fffefa")
    agent = c.spec["intent"].get("agentLayout", {})
    decisions = agent.get("zones", {})
    sections = agent.get("sections", {})
    spans = section_spans(agent["layout"], p["frames"]) if agent.get("compact") else {}
    for i, (heading, group) in enumerate(sections.items(), 1):
        x, _, X, Y = p["frames"][group[0]]["rect"]
        X = max(p["frames"][z]["rect"][2] for z in group if p["frames"][z]["rect"][3] == Y)
        if spans:
            x = spans[group[0]][0]
            X = max(spans[z][1] for z in group)
        line([(x, Y), (X, Y)], "#c7d6d4", 0.8)
        line([(x, Y), (x+24, Y)], green, 2.5)
        text(x+2, Y-17, f"{i:02}", 11, green)
        text(x+30, Y-17, heading, min(14, (X-x-38)/len(heading)), ink)
    for f in (() if sections else p["frames"].values()):
        x, y, X, Y = f["rect"]
        if f.get("outline", True):
            rect((x, y, X, Y), "#81969c", "#ffffff", "5 4")
        text(x + 10, Y - 17, f["title"], min(13 if decisions else 10, (X - x - 24) / len(f["title"])), "#365764")
    nets = {}
    for a, b, n, z in edges(p):
        nets.setdefault(n, []).append((a, b, z))
    for n, lines in nets.items():
        out.append(f'<g class="net"><title>{escape(n)}</title>')
        for a, b, z in lines:
            line([a, b], green, 0.9, zone=z)
        for q in sorted({pt for pair in lines for pt in pair[:2]}):
            arms = set()
            for a, b, _ in lines:
                if on(q, a, b):
                    for u, v in (a, b):
                        if (u, v) != q:
                            arms.add(((u > q[0]) - (u < q[0]), (v > q[1]) - (v < q[1])))
            if len(arms) >= 3:
                out.append(f'<circle cx="{q[0]}" cy="{-q[1]}" r="2" fill="{green}"/>')
        out.append("</g>")
    for key, v in p["parts"].items():
        ref = key.split("__")[0]
        card = c.cards[ref]
        out.append(
            f'<g data-ref="{escape(ref)}"><title>{escape(key + " · " + card["model"] + " · " + card["code"])}</title>'
        )
        x, y, X, Y = v["bbox"]
        mx, my = (x + X) / 2, (y + Y) / 2
        pins = {k.rsplit(".", 1)[1]: t for k, t in p["pins"].items() if k.rsplit(".", 1)[0] == key}
        unit = next(u for u in card["units"] if set(pins) == {q["pinNumber"] for q in u["pins"]})
        names = {q["pinNumber"]: q["pinName"] for q in unit["pins"]}
        outs = [q for q, n in names.items() if n.upper().startswith("OUT")]
        decision = decisions.get(v["zone"], {})
        button = decision.get("draw") == "contact" and decision.get("core") == key
        rows = sorted({w for u, w, a in pins.values()})
        if "enclosure" in v:
            rect(v["bbox"], red)
            bars, figures = placed(v)
            for seq in list(bars.values()) + figures:
                line(seq)
        elif (button and len(pins) == 4 and len(rows) == 2 and
              all({a for u,w,a in pins.values() if w == py} == {0,180} and
                  len({c.physical_pins[ref+"."+no] for no,(_,w,_) in pins.items() if w==py}) == 1
                  for py in rows)):
            # Four-pad momentary contact. Keep both pin pairs at their measured anchors.
            cy = sum(rows) / 2
            gap = min(7, (rows[1]-rows[0])/4)
            for no,(u,w,a) in pins.items():
                line([(u,w),(mx,w)])
                text((u+mx)/2,w+2,no,5,ink,0,"middle")
            for py,dy in zip(rows,(-gap,gap)):
                line([(mx,py),(mx,cy+dy)])
                out.append(f'<circle cx="{mx}" cy="{-cy-dy}" r="1.9" fill="{red}"/>')
            line([(mx-5,cy-gap-2),(mx-5,cy+gap+2)],width=1.5)
            line([(mx-5,cy),(mx-12,cy)])
            line([(mx-12,cy-4),(mx-12,cy+4)],width=1.5)
        elif card["kind"] == "L" and len(pins) == 2 and len({v[2] % 180 for v in pins.values()}) == 1:
            vertical = next(iter(pins.values()))[2] % 180 == 90
            start, stop = sorted(pins.values(), key=lambda p: p[int(vertical)])
            span = stop[int(vertical)] - start[int(vertical)]
            coil = min(span, (Y - y if vertical else X - x))
            lead = (span - coil) / 2
            h = max(1, (X - x if vertical else Y - y) - 0.5)
            q = coil / 4
            d = f"M0 0H{lead}" + (f" q{q / 2} {-2 * h} {q} 0" * 4) + f" H{span}"
            out.append(
                f'<path transform="translate({start[0]} {-start[1]}) rotate({-90 if vertical else 0})" d="{d}" stroke="{red}" fill="none"/>'
            )
        elif c.analysis["components"][ref]["category"] == "capacitor" and len(pins) == 2:
            for u, w, a in pins.values():
                if a % 180 == 0:
                    q = mx + copysign(2, u - mx)
                    line([(u, w), (q, w)])
                    line([(q, my - 9), (q, my + 9)])
                else:
                    q = my + copysign(2, w - my)
                    line([(u, w), (u, q)])
                    line([(mx - 9, q), (mx + 9, q)])
        elif (
            len(outs) == 1
            and any(n.upper().startswith("IN") and n.endswith("-") for n in names.values())
            and pins[outs[0]][2] == 0
        ):
            line([(x, y), (X, my), (x, Y), (x, y)])
            for no, (u, w, a) in pins.items():
                if a == 180:
                    line([(u, w), (x, w)])
                    text(x + 2, w - 2, "−" if names[no].endswith("-") else "+", 6, red)
                elif a == 0:
                    line([(u, w), (X, w)])
                else:
                    line([(u, w), (mx, my + (Y - my) / 2 * (1 if a == 90 else -1))])
                text(u + 3 if a == 180 else u - 8, w + 2, no, 5)
        else:
            rect(v["bbox"], red, "#fffcf4")
            for no, (u, w, a) in pins.items():
                dest = [(X, w), (u, Y), (x, w), (u, y)][a // 90]
                line([(u, w), dest])
                if len(pins) > 2:
                    if a in (0, 180):
                        # Keep long physical pin numbers clear of wires and NC crosses.
                        east = a == 0
                        long = len(no) > 2
                        msg = (
                            (names[no] + " " + no if east else no + " " + names[no]) if long else names[no]
                        )
                        if not long:
                            px, py = move(dest, a, 4)
                            text(px, py + 1.4, no, 4.7, ink, 0, "middle")
                        avail = (X - x - 6) * (0.70 if long else 0.46)
                        h = min(5.25, avail / max(1, 0.62 * len(msg)))
                        if h >= 3.5 and y + 3 <= w <= Y - 3:
                            text(
                                X - 2 if east else x + 2,
                                w - 0.35 * h,
                                msg,
                                h,
                                red,
                                0,
                                "end" if east else "start",
                            )
                    else:
                        px, py = move(dest, a, 5)
                        text(px + 2, py, no, 4.6, ink)
        for no, (u, w, a) in pins.items():
            net = c.physical_pins[ref + "." + no]
            if net == "!NC":
                for t in (-1, 1):
                    line([(u - 2, w - t * 2), (u + 2, w + t * 2)], ink)
            out.append(
                f'<circle cx="{u}" cy="{-w}" r="2" fill="none" pointer-events="all"><title>{escape(ref + "." + no + "  " + names[no] + "  " + net)}</title></circle>'
            )
        out.append("</g>")
    for t in p["predicted"]:
        k = t["designator"]
        card = c.cards[k.split("__")[0]]
        caption(
            box(t["bbox"]),
            k.replace("__", ".") if t["key"] == "Designator" else card["value"] or card["model"],
        )
    for w in p["wires"]:
        if w["label"]:
            caption(label_area(w), w["net"], w["points"][0][0] == w["points"][-1][0])
    for m in p["marks"]:
        x, y = m["x"], m["y"]
        glyph = flag_glyph(m)
        if glyph:
            for a, b in glyph:
                line([a, b])
        elif m["kind"].startswith("net_port"):
            # Native output: 10u stem, then a 30u outward-pointing chevron.
            # The previous generic outline pointed back toward the chip.
            path = (
                "M0 0H10M10 -5H30L40 0L30 5H10Z"
                if m["kind"] == "net_port_out" else "M0 0L5 -5H36V5H5Z"
            )
            out.append(
                f'<path d="{path}" transform="translate({x} {-y}) rotate({-m["rotation"]})" stroke="{red}" fill="none"/>'
            )
        a, b, r, t = flag_caption(m)
        vertical = m["rotation"] % 180 != 0 if glyph else t - b > r - a
        caption((a, b, r, t), m["net"], vertical, font=7 if glyph else None)
    for note in p.get("notes", []):
        a, b, r, t = note["rect"]
        out.append(
            f'<g class="ownership" data-ref="{escape(note["ref"])}"><title>{escape(note["owner"])} · 点击查看推测依据</title>'
        )
        rect(note["rect"], "#c78535", "#fff4dc")
        text((a + r) / 2, b + 2.6, note["text"], 6.7, "#924507", anchor="middle")
        out.append("</g>")
    if not full:
        title = c.source.get("title", "离线原理图")
        text(left + 16, top - 23, title, min(15, (right - left - 32) / len(title)), ink)
        text(
            left + 16,
            top - 38,
            f"离线预览   /   {len(c.cards)} 件   ·   {len(p['pins'])} 脚   ·   未实绘",
            min(8, (right - left - 32) / 24),
            green,
        )
    elif c.spec["intent"]["keepouts"]:
        x, y, X, Y = c.spec["intent"]["keepouts"][0]
        rect((x, y, X, Y), "#b9cece", "#f1f6f5")
        text(x + 20, Y - 31, "OFFLINE     /     仅供离线审阅", 10, green)
        text(
            x + 20,
            Y - 69,
            c.source.get("title", "电路草图"),
            min(21, (X - x - 40) / max(1, len(c.source.get("title", "")))),
        )
        text(
            x + 20,
            Y - 102,
            f"{len(c.cards)} 个器件      {len(p['parts'])} 个符号      {len(p['pins'])} 个端子      {len(c.spec['connectivity']['nets'])} 个网络",
            12,
        )
        text(x + 20, y + 28, "按测量几何示意，文字和图形近似。未连接编辑器，未执行原生 DRC。", 9)
    return "".join(out) + "</svg>"
