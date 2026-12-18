"""Opt-in single-sheet constraints. Names and terminal identities, never placement coordinates."""

import itertools
from collections import Counter
from copy import deepcopy

from circuit import fields, require, text
from orthogonal import tick


def need(ok, at, message):
    require(ok, "DESIGN_INTENT", at, message, "核对分区、真实脚号、角色与相对顺序")


def names(items, at, minimum=1):
    need(isinstance(items, list) and len(items) >= minimum and all(map(text, items)), at, "需要名称数组")
    need(len(set(items)) == len(items), at, "重复的器件或引脚")
    return items


def compile_connections(doc, pins):
    """Expand only confirmed physical constraints, before partitioning."""
    agent = doc["designIntent"]
    fields(agent, "focus sheet zones layout fitOneOf sections links compact", "designIntent")
    base = deepcopy(doc.get("connectionIntent", {}))
    need(isinstance(base, dict), "connectionIntent", "需要连接对象")
    if "sheet" in agent:
        need(
            text(agent["sheet"]) and base.get("sheet", agent["sheet"]) == agent["sheet"],
            "sheet",
            "页面不一致",
        )
    need(isinstance(base.get("local", []), list), "local", "需要实线组数组")
    rows = agent.get("zones", {})
    need(isinstance(rows, dict), "zones", "需要区域决策表")

    def ends(group, at):
        sets = []
        for r in names(group, at, 2):
            table = {k: n for k, n in pins.items() if k.rsplit(".", 1)[0] == r}
            need(
                len(table) == len(set(table.values())) == 2
                and all(not n.startswith("!") for n in table.values()),
                at,
                "需要两端异网器件 " + r,
            )
            sets.append({n: k for k, n in table.items()})
        need(all(t.keys() == sets[0].keys() for t in sets), at, "并联组两端网络不一致")
        return [[t[n] for t in sets] for n in sorted(sets[0])]

    choices = agent.get("fitOneOf", [])
    need(isinstance(choices, list), "fitOneOf", "需要装配组数组")
    for g in choices:
        ends(g, "fitOneOf")
    for title, row in rows.items():
        fields(
            row,
            "anchors inline addLocal bus draw core flipX flipY leftToRight topToBottom horizontal vertical reason spread",
            title,
        )
        for key in ("inline", "addLocal", "leftToRight", "topToBottom"):
            need(isinstance(row.get(key, []), list), title, key + " 必须为数组")
            for group in row.get(key, []):
                names(group, title, 2)
        for group in row.get("addLocal", []):
            base.setdefault("local", []).append(group)
        if "bus" in row:
            base.setdefault("local", []).extend(ends(row["bus"], title))
        for seq in row.get("inline", []):
            need(
                len(seq) == 4 and all(p in pins and not pins[p].startswith("!") for p in seq),
                title,
                "串入点必须指定四个有效端子",
            )
            a, b, c, d = seq
            ref = b.rsplit(".", 1)[0]
            need(
                {b, c} == {p for p in pins if p.rsplit(".", 1)[0] == ref}
                and pins[a] == pins[b] != pins[c] == pins[d],
                title,
                "串入件两侧不匹配 " + str(seq),
            )
    if base and "sheet" in agent:
        base["sheet"] = agent["sheet"]
    return base


def bind(agent, zones, spec, pins):
    keys = dict(zip(zones, spec["intent"]["roles"], strict=True))
    result = {}
    if "focus" in agent:
        need(
            text(agent["focus"]) and any(agent["focus"] in z["parts"] for z in zones.values()),
            "focus",
            "核心器件不存在",
        )
    for title, row in agent.get("zones", {}).items():
        need(title in keys, title, "不存在的分区")
        z = keys[title]
        refs = set(zones[title]["parts"])
        need(spec["intent"]["roles"][z] == {r: r for r in refs}, title, "本版只支持单单元物理位号")
        local = {k: n for k, n in pins.items() if k.rsplit(".", 1)[0] in refs and not n.startswith("!")}
        if "anchors" in row:
            for p in names(row["anchors"], title):
                need(p not in local and pins.get(p) in local.values(), title, "区外锚点不匹配 " + p)
        for seq in row.get("inline", []):
            need(seq[1] in local and seq[2] in local, title, "串入件不在本区")
        for group in row.get("addLocal", []):
            need(set(group) <= local.keys(), title, "直连组超出本区")
        for group in row.get("leftToRight", []) + row.get("topToBottom", []):
            need(set(group) <= refs, title, "排序成员超出本区")
        for key in ("horizontal", "vertical"):
            if key in row:
                for r in names(row[key], title):
                    need(
                        sum(p.rsplit(".", 1)[0] == r for p in local) == 2,
                        title,
                        "方向要求仅适用本区两端件 " + r,
                    )
        for key in ("flipX", "flipY"):
            if key in row:
                need(type(row[key]) is bool and "core" in row, title, "翻转需要核心器件及布尔值")
        if "core" in row:
            need(text(row["core"]) and row["core"] in refs, title, "核心器件与分区不符")
        if "spread" in row:
            need(type(row["spread"]) is bool and row.get("draw") == "fan", title, "spread 适用于 fan")
        if "bus" in row:
            need(set(row["bus"]) == refs, title, "母线必须覆盖整组")
            need(row.get("draw") == "bank", title, "母线请选择 bank")
        if "draw" in row:
            need(
                row["draw"]
                in (
                    "fan",
                    "bank",
                    "seriesFan",
                    "supply",
                    "contact",
                    "loads",
                    "protection",
                    "receptacle",
                    "shunts",
                ),
                title,
                "未知构图方式",
            )
            if row["draw"] == "bank":
                need("bus" in row, title, "缺少并联组")
            elif row["draw"] == "shunts":
                need(
                    row.get("topToBottom") and set(row["topToBottom"][0]) == refs,
                    title,
                    "请提供全部支路上下顺序",
                )
            else:
                need("core" in row, title, "缺少核心器件")
            if row["draw"] in ("seriesFan", "protection"):
                need(row.get("inline"), title, "缺少串入通道")
            if row["draw"] in ("bank", "shunts"):
                need("core" not in row, title, "无源组不能指定核心器件")
            need("policy" not in zones[title] and "flow" not in zones[title], title, "请只选择一种构图策略")
        result[z] = row
    layout = agent.get("layout")
    subtrees = set()
    if layout is not None:
        seen = []

        def visit(node):
            if isinstance(node, str):
                need(node in keys, node, "未知布局区域")
                seen.append(node)
                subtrees.add((keys[node],))
                return keys[node]
            fields(node, "row column", "layout")
            need(len(node) == 1, "layout", "需要一个 row 或 column")
            axis, children = next(iter(node.items()))
            need(isinstance(children, list) and len(children) >= 2, "layout", "至少两个子区域")
            start = len(seen)
            group = [visit(child) for child in children]
            subtrees.add(tuple(keys[t] for t in seen[start:]))
            return {axis: group}

        layout = visit(layout)
        need(Counter(seen) == Counter(keys.keys()), "layout", "整页必须覆盖每个区域一次")
    bound = {"zones": result, "layout": layout}
    if "compact" in agent:
        need(type(agent["compact"]) is bool and "sections" in agent, "compact", "需要布尔值和整页标题分组")
        bound["compact"] = agent["compact"]
    if "sections" in agent or "links" in agent:
        sections = agent.get("sections")
        need(layout and isinstance(sections, dict), "sections", "需要整页布局与标题分组")
        groups = {}
        for heading, titles in sections.items():
            need(text(heading), "sections", "标题不能为空")
            group = names(titles, heading)
            need(set(group) <= keys.keys(), heading, "未知区域")
            groups[heading] = [keys[t] for t in group]
            need(tuple(groups[heading]) in subtrees, heading, "标题分组必须按布局顺序覆盖完整子树")
        need(
            Counter(itertools.chain.from_iterable(groups.values())) == Counter(keys.values()),
            "sections",
            "标题必须覆盖每个区域一次",
        )
        owner = {r: keys[t] for t, zone in zones.items() for r in zone["parts"]}
        links = []
        need(isinstance(agent.get("links", []), list), "links", "需要跨区端子对数组")
        for pair in agent.get("links", []):
            need(len(names(pair, "links", 2)) == 2 and all(p in pins for p in pair), "links", "端子对无效")
            n = pins[pair[0]]
            it = spec["intent"]
            need(
                n == pins[pair[1]]
                and not n.startswith(("!", "$"))
                and (n in it["rails"] or n in it["interfaces"]),
                "links",
                "需要同名接口或电源域 " + str(pair),
            )
            refs = [p.rsplit(".", 1)[0] for p in pair]
            need(
                all(r in owner and it["roles"][owner[r]].get(r) == r for r in refs), "links", "需要单单元端子"
            )
            z, k = [owner[r] for r in refs]
            need(
                z != k and not any(x["net"] == n and set(x["zones"]) == {z, k} for x in links),
                "links",
                "重复或同区连接 " + str(pair),
            )
            links.append(
                {
                    "pins": pair,
                    "net": n,
                    "zones": [z, k],
                    "power": n in it["rails"],
                    "returnBus": n in it["returns"],
                }
            )
        for link in links:
            if link["returnBus"]:
                need(
                    any(
                        item["power"] and not item["returnBus"] and item["zones"] == link["zones"]
                        for item in links
                    ),
                    "links",
                    "返回母线需要同方向的供电连接",
                )
        bound.update(sections=groups, links=links)
    return bound


def check_zone(row, plan):
    parts = plan["parts"]
    errors = []
    if row.get("draw"):
        from audit import edges
        from geometry import label_area
        from layout import bounds, intersects

        # The ordinary electrical check permits a same-net tee. Its vertical
        # branch must still leave the visible name on the horizontal wire clear.
        lines = edges(plan)
        for wire in plan["wires"]:
            if not wire["label"] or wire["points"][0][1] != wire["points"][-1][1]:
                continue
            left, bottom, right, top = label_area(wire)
            for a, b, net, _ in lines:
                if (
                    net == wire["net"]
                    and a[0] == b[0]
                    and intersects((left - 2, bottom + 0.5, right + 2, top), bounds(a, b))
                ):
                    errors.append(["name-on-branch", net, a, b])
    for key, axis, sign in (("leftToRight", "x", 1), ("topToBottom", "y", -1)):
        for group in row.get(key, []):
            values = [sign * parts[r][axis] for r in group]
            if any(x >= y for x, y in itertools.pairwise(values)):
                errors.append([key, group])
    for key, axis in (("horizontal", 1), ("vertical", 0)):
        for r in row.get(key, []):
            pts = [p for k, p in plan["pins"].items() if k.rsplit(".", 1)[0] == r]
            if len(pts) != 2 or pts[0][axis] != pts[1][axis] or pts[0][1 - axis] == pts[1][1 - axis]:
                errors.append([key, r])
    if "core" in row and (row.get("draw") or "flipX" in row or "flipY" in row):
        p = parts[row["core"]]
        if (bool(p.get("mirror")), p["rotation"]) != (
            row.get("flipX", False) != row.get("flipY", False),
            180 if row.get("flipY") else 0,
        ):
            errors.append(["core-pose", row["core"]])
    return errors


def check_page(agent, plan):
    failures = []
    for z, row in agent["zones"].items():
        local = dict(plan, wires=[w for w in plan["wires"] if w["zone"] == z])
        failures.extend([z, *e] for e in check_zone(row, local))

    def inspect(node):
        if isinstance(node, str):
            return plan["frames"][node]["rect"]
        axis, children = next(iter(node.items()))
        boxes = [inspect(t) for t in children]
        for a, b in itertools.pairwise(boxes):
            if a[2] >= b[0] if axis == "row" else a[1] <= b[3]:
                failures.append(["page-order", axis, a, b])
        return [op(box[i] for box in boxes) for i, op in enumerate((min, min, max, max))]

    if agent["layout"]:
        inspect(agent["layout"])
    if "sections" in agent:
        from page_links import check_links

        failures.extend(check_links(agent, plan))
    return failures


def place_page(spec, choices):
    """Measure bottom-up, allocate gutters top-down. Never permute authored siblings."""
    agent = spec["intent"]["agentLayout"]
    tree = agent["layout"]
    left, bottom, right, top = spec["intent"]["sheet"]
    compact = agent.get("compact", False)
    gap = 10 if compact else 20
    links = [link["zones"] for link in agent.get("links", [])]

    def leaves(node):
        if isinstance(node, str):
            return {node}
        return set().union(*(leaves(child) for child in next(iter(node.values()))))

    def measure(node):
        if isinstance(node, str):
            return choices[node]["w"], choices[node]["h"]
        axis, children = next(iter(node.items()))
        sizes = [measure(c) for c in children]
        return tuple(
            sum(v) + gap * (len(v) - 1) if i == (axis == "column") else max(v)
            for i, v in enumerate(zip(*sizes))
        )

    w, h = measure(tree)
    packs = []
    for x0, y0, x1, y1 in [
        (left, bottom, right, top),
        (left, max([bottom] + [k[3] for k in spec["intent"]["keepouts"]]), right, top),
    ]:
        if w + 40 > x1 - x0 or h + 40 > y1 - y0:
            continue
        rects = {}

        def allocate(node, x, y, width, height, rects=rects):
            if isinstance(node, str):
                rects[node] = [x, y - height, x + width, y]
                return
            axis, children = next(iter(node.items()))
            col = axis == "column"
            lengths = [measure(child)[int(col)] for child in children]
            slack = (height if col else width) - sum(lengths) - gap * (len(children) - 1)
            if compact and not col and slack:
                # Give spare width to the outside of a continuous path.
                # Anchor a chain to the neighbor it feeds, or center a standalone chain.
                groups = [leaves(child) for child in children]
                if all(any(z in a and k in b for z, k in links) for a, b in itertools.pairwise(groups)):
                    own = set.union(*groups)
                    incoming = any(z not in own and k in own for z, k in links)
                    outgoing = any(z in own and k not in own for z, k in links)
                    x += tick(slack / 2) if incoming == outgoing else slack if outgoing else 0
                    slack = 0
            total = sum(lengths)
            used = extra = 0
            for child, length in zip(children, lengths):
                used += length
                cumulative = tick(slack * used / total)
                size = length + cumulative - extra
                extra = cumulative
                allocate(child, x, y, width if col else size, size if col else height)
                if col:
                    y -= size + gap
                else:
                    x += size + gap

        width = w if compact else max(w, min(tick(w * 1.12), tick(x1 - x0 - 50)))
        height = max(h, min(tick(h * 1.12), tick(y1 - y0 - 50)))
        allocate(tree, tick((x0 + x1 - width) / 2), tick((y0 + y1 + height) / 2), width, height)
        from layout import intersects

        if not any(intersects(b, k) for b in rects.values() for k in spec["intent"]["keepouts"]):
            packs.append((0, rects))
            break
    return packs
