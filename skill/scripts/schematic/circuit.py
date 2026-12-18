"""Compile an unplaced physical pin table. This layer has no editor or workspace binding."""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass

from catalogue import number_key
from geometry import normalize, rectangle


_RETURN_RAIL_RE = re.compile(
    r"^(?:[A-Z0-9]+[-_])?(?:GND|PGND|AGND|DGND|SGND|GNDA|GNDD|VSS|VSSA|VSSD|PE|EARTH|CHASSIS|RTN|0V)(?:[-_][A-Z0-9]+)?$"
    r"|^(?:[A-Z0-9]+[-_])?COM(?:[-_][A-Z0-9]+)?$"
)


def is_return_rail(name):
    """Return True for standard electrical ground/return domain rail names (GND, PGND, AGND, DI_GND, PE, etc.)."""
    s = str(name or "").strip().upper()
    if not s or s.startswith(("$", "!")):
        return False
    return bool(_RETURN_RAIL_RE.match(s))


def infer_returns(rails, explicit=None):
    """Return explicit return rails if declared; otherwise infer all return domains from rails plus rails[-1]."""
    if explicit is not None:
        return strings(explicit, "returns")
    inferred = [r for r in rails if is_return_rail(r) or r == rails[-1]]
    return inferred or [rails[-1]]


class Issue(ValueError):
    def __init__(self, code, at, message, fix):
        self.detail = dict(code=code, at=at, message=message, fix=fix)
        super().__init__(message)


def require(test, code, at, message, fix):
    if not test:
        raise Issue(code, at, message, fix)


def fields(obj, allowed, at):
    require(isinstance(obj, dict), "FORMAT", at, "需要 JSON 对象", "检查示例 circuit.json 的相应字段")
    extra = sorted(set(obj) - set(allowed.split()))
    require(
        not extra, "UNKNOWN_FIELD", at, f"无法识别 {extra}", f"可用字段为 {allowed}，不要提供坐标或走线"
    )


def text(v):
    return isinstance(v, str) and v.strip() == v and bool(v) and not any(ord(c) < 32 for c in v)


def strings(seq, at):
    require(
        isinstance(seq, list) and all(text(v) for v in seq) and len(seq) == len(set(seq)),
        "LIST",
        at,
        "应为不重复的名称数组",
        "检查遗漏、重复和空字符串",
    )
    return seq


@dataclass
class Circuit:
    spec: dict
    geometry: dict
    sizes: dict
    shapes: dict
    expand: dict
    cards: dict
    physical_pins: dict
    zones: dict
    source: dict
    graph: object
    analysis: dict


def compile_circuit(doc, catalog):
    fields(doc, "title paper rails returns parts zones interfaces ports crossPage owners hints semantics connectionIntent designIntent", "circuit.json")
    parts = doc.get("parts")
    require(
        isinstance(parts, dict) and parts,
        "EMPTY",
        "parts",
        "没有器件",
        "用 parts 搜索料号，按物理位号填写每个脚的连接",
    )
    rails = strings(doc.get("rails"), "rails")
    require(
        rails and all(not r.startswith(("$", "!")) for r in rails),
        "RETURN",
        "rails",
        "缺少实名回流网络",
        "将公共回流放在 rails 末位",
    )
    returns = infer_returns(rails, doc.get("returns"))
    require(
        set(returns) <= set(rails) and rails[-1] in returns,
        "RETURN",
        "returns",
        "回流域与供电声明矛盾",
        "returns 必须属于 rails 且包含最后一个网络",
    )
    require(text(doc.get("title", "未命名原理图")), "TITLE", "title", "标题无效", "填写简短标题")
    # Page outlines only. No symbol locations or wire geometry are used here.
    papers = {
        "A4": ([0, 0, 1170, 825], [468, 0, 1170, 198]),
        "A3": ([0, 0, 1655, 1170], [943, 10, 1645, 190]),
        "A2": ([0, 0, 2340, 1655], [1628, 10, 2330, 190]),
        "A1": ([0, 0, 3310, 2340], [2598, 10, 3300, 190]),
    }
    paper = doc.get("paper", "A4")
    require(
        text(paper) and paper in papers,
        "PAPER",
        "paper",
        "未知图纸规格",
        "选择 A4 或 A3。实绘前核实真实图框",
    )
    frame, title_strip = papers[paper]
    ir = dict(schemaVersion="1.4", components=[], connections=[], nets=[])
    it = dict(
        roles={},
        framing="content",
        rails=rails,
        returns=returns,
        signals=[],
        pinOwners={},
        lcsc={},
        sheet=frame,
        keepouts=[title_strip],
    )
    spec = dict(connectivity=ir, intent=it, properties={})
    components = []
    metrics = []
    inst = {}
    expand = {}
    used = {}
    nets = {}
    pins = {}
    owners = {}
    for ref in sorted(parts, key=number_key):
        at = "parts." + ref
        require(
            re.fullmatch(r"[A-Z]+[1-9][0-9]*", ref),
            "REF",
            at,
            "位号应唯一且不带单元后缀",
            "使用 R1、U2、USB1 等物理位号，一个封装仅列一次",
        )
        row = parts[ref]
        require(
            isinstance(row, list) and len(row) >= 2 and text(row[0]),
            "ROW",
            at,
            "缺少料号或逐脚连接",
            "填写 [料号, {脚号: 网络}]，两脚 1、2 可简写",
        )
        code = row[0]
        require(
            code in catalog,
            "PART",
            at,
            "未收录器件 " + code,
            "用 parts 查询准确料号，或用 learn 从已核验测量页生成 parts.json",
        )
        card = used[ref] = catalog[code]
        units = card["units"]
        wanted = [p["pinNumber"] for u in units for p in u["pins"]]
        if len(row) == 3 and sorted(wanted) == ["1", "2"]:
            row = [code, {"1": row[1], "2": row[2]}]
        require(
            len(row) == 2 and isinstance(row[1], dict),
            "PIN_TABLE",
            at,
            "多脚器件必须按物理脚号传入网络",
            "用 parts " + code + " 查看脚表",
        )
        table = row[1]
        diff = sorted(set(wanted) ^ set(table), key=number_key)
        require(
            not diff and len(wanted) == len(set(wanted)),
            "PIN_SET",
            at,
            f"缺失、重复或多余的脚号 {diff}",
            "核对 parts " + code + "，真正的 NC 写 !NC，明确留空写 !OPEN，不推测缺脚",
        )
        expand[ref] = []
        for i, u in enumerate(units, 1):
            k = ref if len(units) == 1 else f"{ref}__{i}"
            expand[ref].append(k)
            if k != ref:
                inst[k] = dict(physical=ref, unit=u["unit"])
            device = dict(
                libraryUuid=card["libraryUuid"], deviceUuid=card["deviceUuid"], name=card["model"]
            )
            c = dict(id=k, ref=k, pins=[], device=device, footprint=card["footprint"])
            ir["components"].append(c)
            it["lcsc"][k] = code
            spec["properties"][k] = {"Value": card["value"]} if card["value"] else {}
            geom = dict(
                componentType="part", designator=k, x=0, y=0, rotation=0, bbox=u["bbox"], pins=u["pins"]
            )
            if "enclosure" in u:
                geom["enclosure"] = u["enclosure"]
            components.append(geom)
            display = k.replace("__", ".")
            for field, (w, h) in (("Name", u["nameSize"]), ("Designator", (max(12, 6 * len(display)), 9))):
                metrics.append(
                    dict(componentType="part", designator=k, key=field, bbox=rectangle([0, 0, w, h]))
                )
            for p in u["pins"]:
                q = p["pinNumber"]
                name = table[q]
                token = ref + "." + q
                require(
                    text(name)
                    and name.upper() not in ("NC", "N/C", "OPEN", "$", "?")
                    and (not name.startswith("!") or name in ("!NC", "!OPEN")),
                    "PIN_STATE",
                    token,
                    "脚状态不明确",
                    "提供网络名、!NC 或 !OPEN，匿名网写 $加唯一名称",
                )
                pins[token] = name
                owners[token] = k + "." + q
                pin = dict(number=q, name=p["pinName"], noConnected=name == "!NC")
                c["pins"].append(pin)
                if name == "!OPEN":
                    pin["connectionState"] = "unconnected"
                elif name != "!NC":
                    nid = nets.setdefault(name, "N" + str(len(nets) + 1))
                    ir["connections"].append(dict(componentId=k, pinNumber=q, netId=nid))
    if inst:
        spec["instances"] = inst
    ir["nets"] = [dict(id=nid, name=n) for n, nid in nets.items()]
    it["signals"] = sorted(n for n in nets if n not in rails and not n.startswith("$"))
    extra = sorted(set(rails) - nets.keys())
    require(not extra, "UNUSED_RAIL", "rails", f"未接入的供电域 {extra}", "核对逐脚网名和大小写")
    for n, count in Counter(pins.values()).items():
        require(
            not n.startswith("$") or count >= 2,
            "ANONYMOUS",
            n,
            "匿名网只有一个端子",
            "接回遗漏端子。仅在真实对外接口使用有名网络",
        )
    cuts = strings(doc.get("interfaces", []), "interfaces")
    require(
        set(cuts) <= set(it["signals"]),
        "INTERFACE",
        "interfaces",
        "跨区接口必须是已有实名信号",
        "只列真实对外信号，供电写入 rails",
    )
    it["interfaces"] = cuts
    cross_ports = {}
    for pkey in ("ports", "crossPage"):
        pspec = doc.get(pkey)
        if isinstance(pspec, dict):
            for n, direction in pspec.items():
                if isinstance(n, str) and n in nets and n not in rails and not n.startswith(("$", "!")):
                    low = str(direction or "bi").strip().lower()
                    if low in ("in", "input", "net_port_in"):
                        cross_ports[n] = "net_port_in"
                    elif low in ("out", "output", "net_port_out"):
                        cross_ports[n] = "net_port_out"
                    else:
                        cross_ports[n] = "net_port_bi"
        elif isinstance(pspec, list):
            for n in pspec:
                if isinstance(n, str) and n in nets and n not in rails and not n.startswith(("$", "!")):
                    cross_ports.setdefault(n, "net_port_bi")
    connection = doc.get("connectionIntent")
    if "designIntent" in doc:
        from design_intent import compile_connections
        connection = compile_connections(doc, pins)
    if "connectionIntent" in doc or connection:
        from connection_intent import compile_intent

        try:
            explicit = compile_intent(connection, pins, owners)
            scoped = {v["net"]: "net_port_" + v["direction"] for v in explicit["ports"]}
            if scoped.keys() & set(rails):
                raise ValueError("rail page ports are not supported; keep the existing rail symbols")
            if any(scoped.get(n) != v for n, v in cross_ports.items()):
                raise ValueError("legacy crossPage/ports must match explicit scoped port declarations")
        except ValueError as exc:
            raise Issue("CONNECTION_INTENT", "connectionIntent", str(exc),
                        "Use known terminals and explicit peer IDs; do not infer scope from a name.") from exc
        it["connectionIntent"] = explicit
        cross_ports = scoped
        it["interfaces"] = sorted(set(cuts) | set(scoped))
    if cross_ports:
        it["cross_ports"] = cross_ports
    sem_doc = doc.get("semantics", {})
    require(isinstance(sem_doc, dict), "SEMANTICS", "semantics", "器件语义声明需要对象", "按物理位号填写 category/style/pinRoles/pins")
    for r, cfg in sem_doc.items():
        require(r in expand, "SEMANTICS", f"semantics.{r}", f"未知位号 {r}", "semantics 键必须是 parts 中的物理位号")
        fields(cfg, "category style pinRoles pins", f"semantics.{r}")
        if "style" in cfg:
            require(
                cfg["style"] in ("auto", "topology", "fanout"),
                "SEMANTICS",
                f"semantics.{r}.style",
                f"未知画风 {cfg['style']}",
                "可选 auto、topology 或 fanout",
            )
    if sem_doc:
        spec["semantics"] = sem_doc
    fields_owners = doc.get("owners", {})
    require(isinstance(fields_owners, dict), "OWNER", "owners", "外围归属需要对象", "例如 C2 对应 U1.8")
    for r, port in fields_owners.items():
        require(
            r in expand
            and len(expand[r]) == 1
            and text(port)
            and port in pins
            and port.split(".")[0] != r
            and not pins[port].startswith("!")
            and any(pins[port] == n for p, n in pins.items() if p.startswith(r + ".")),
            "OWNER",
            f"owners.{r}",
            "归属未指向相连的真实端子",
            "核对外围位号和主器件物理脚号",
        )
        it["pinOwners"][r] = owners[port]
    from discovery import TerminalGraph

    graph = TerminalGraph(spec, used, sem_doc).update(doc)
    zones = partition(doc, expand, pins, it)
    analysis = graph.describe(zones)
    if "designIntent" in doc:
        from agent_topology import describe
        from design_intent import bind
        agent = doc["designIntent"]
        it["agentLayout"] = bind(agent, zones, spec, pins)
        analysis["topology"] = describe(graph, zones, agent.get("fitOneOf", []))
        it["agentLayout"]["stages"] = analysis["topology"]["stages"]
        analysis["designIntent"] = agent
    if "connectionIntent" in it:
        analysis["connectionIntent"] = it["connectionIntent"]
    measured = dict(components=components)
    sizes, shapes = normalize(measured, dict(items=metrics))
    return Circuit(spec, measured, sizes, shapes, expand, used, pins, zones, doc, graph, analysis)


def partition(doc, expand, pins, it):
    """Cut named boundaries only. Coalesce same-rail passive families inside unassigned regions."""
    rails = it["rails"]
    nets = defaultdict(set)
    by = defaultdict(list)
    for k, n in pins.items():
        r = k.split(".")[0]
        if not n.startswith("!"):
            by[n].append(r)
            nets[r].add(n)
    owner = {}
    zones = {}
    request = doc.get("zones", {})
    require(isinstance(request, dict), "ZONES", "zones", "请按功能命名分区", "例如 供电 对应器件位号数组")
    for z, row in request.items():
        require(
            text(z) and len(z) <= 36 and not any(c in z for c in "/\\"),
            "ZONE",
            "zones",
            "分区名称无效",
            "使用简短功能名",
        )
        row = dict(parts=row) if isinstance(row, list) else row
        fields(row, "parts flow policy roles style clearRailGlyphs strictRailGlyphs", z)
        require(isinstance(row.get("clearRailGlyphs", False), bool), "STYLE", z,
                "clearRailGlyphs must be Boolean", "Set to true only for clearance-assisted zones")
        if "style" in row:
            require(
                row["style"] in ("auto", "topology", "fanout"),
                "STYLE",
                f"{z}.style",
                f"未知分区画风 {row['style']}",
                "可选 auto、topology 或 fanout",
            )
        refs = strings(row.get("parts"), z + ".parts")
        require(
            refs and set(refs) <= expand.keys() and not set(refs) & owner.keys(),
            "OWNERSHIP",
            z,
            f"分区为空、位号未知或重复 {sorted((set(refs) - expand.keys()) | (set(refs) & owner.keys()))}",
            "每个物理器件仅归属一个功能区",
        )
        zones[z] = dict(row, parts=sorted(refs, key=number_key))
        owner.update(dict.fromkeys(refs, z))
    rest = set(expand) - owner.keys()
    parents = {r: r for r in expand}

    def find(r):
        while parents[r] != r:
            parents[r] = parents[parents[r]]
            r = parents[r]
        return r

    def link(group, reason):
        targets = {owner[r] for r in group if r in owner}
        require(
            len(targets) <= 1,
            "SPLIT",
            reason,
            f"必须实线连接的端子分属 {sorted(targets)}",
            "合并相关分区。只有真实实名接口可加入 interfaces",
        )
        a, *tail = group
        for b in tail:
            p, q = find(a), find(b)
            parents[max(p, q)] = min(p, q)

    for n, refs in by.items():
        if n not in rails and n not in it["interfaces"]:
            link(refs, n)
    # Explicit same-island paths cannot be broken by a rail or an interface cut.
    for row in it.get("connectionIntent", {}).get("local", ()):
        link([p.rsplit(".", 1)[0].split("__")[0] for p in row["pins"]], row["net"])
    for group in it.get("associations", []):
        link(group, "channels")
    for r, t in it["pinOwners"].items():
        link([r, t.split(".")[0].split("__")[0]], r)
    assigned = defaultdict(set)
    for r, z in owner.items():
        assigned[find(r)].add(z)
    groups = defaultdict(list)
    for r in sorted(rest, key=number_key):
        root = find(r)
        ts = assigned[root]
        require(len(ts) <= 1, "SPLIT", r, "未归组的支路跨接多个功能区", "明确接口或合并分区")
        if ts:
            zones[next(iter(ts))]["parts"].append(r)
        else:
            groups[root].append(r)
    families = defaultdict(list)
    for r, rs in groups.items():
        supply = tuple(n for n in rails if any(n in nets[v] for v in rs))
        if (
            len(rs) <= 2
            and supply
            and all(
                len(nets[v]) == 2 and len(expand[v]) == 1 and sum(k.startswith(v + ".") for k in pins) == 2
                for v in rs
            )
        ):
            families[supply, len(rs)].extend(rs)
        else:
            families[r].extend(rs)
    for j, refs in enumerate(families.values(), 1):
        title = "功能区 " + str(j)
        while title in zones:
            title += "_"
        zones[title] = dict(parts=sorted(refs, key=number_key), auto=True)
    for i, (title, row) in enumerate(zones.items(), 1):
        members = [k for r in row["parts"] for k in expand[r]]
        roles = row.get("roles", {k: k for k in members})
        require(
            isinstance(roles, dict)
            and all(text(k) and text(v) for k, v in roles.items())
            and sorted(roles.values()) == sorted(members),
            "ROLE",
            title,
            "角色与符号没有一一对应",
            "常规电路省略 roles。显式策略使用角色到符号 ID 的完整映射",
        )
        it["roles"]["z" + str(i)] = roles
        require(isinstance(row.get("strictRailGlyphs", False), bool), "STYLE", title,
                "strictRailGlyphs must be Boolean", "Use true only where glyph clearance is required")
        if row.get("strictRailGlyphs"):
            it.setdefault("strictRailGlyphZones", []).append("z" + str(i))
        if row.get("clearRailGlyphs"):
            it.setdefault("clearRailGlyphZones", []).append("z" + str(i))
    return zones
