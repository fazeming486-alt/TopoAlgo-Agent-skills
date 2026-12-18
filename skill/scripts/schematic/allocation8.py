"""Partition by physical unit and electrical connectivity, before considering page geometry."""

import re
from collections import Counter, defaultdict

from automatic import signature
from catalogue import number_key
from circuit import Issue, fields, require, text


def ref(k):
    return k.split("@")[0]


def physical(t):
    k, p = t.rsplit(".", 1)
    return ref(k) + "." + p


def exact(value, code, at, why):
    require(value, code, at, why, "核对原生单元、物理脚和页面核心声明，不能通过重命名网络切开连接")


class Board:
    def __init__(self, doc, cards):
        fields(doc, "title parts pages rails returns owners paper shorts scope semantics interfaces crossPage", "circuit.json")
        self.doc = doc
        self.semantics_overrides = doc.get("semantics", {})
        exact(isinstance(doc.get("rails"), list) and doc["rails"], "RAIL", "rails", "必须声明电源及回流域")
        self.rails = set(doc["rails"])
        from circuit import infer_returns
        self.returns = set(infer_returns(doc["rails"], doc.get("returns")))
        exact(
            self.returns
            and self.returns <= self.rails
            and all(text(v) and not v.startswith(("$", "!")) for v in self.rails),
            "RAIL",
            "rails",
            "回流和供电声明异常",
        )
        self.units = {}
        self.card = {}
        self.tables = {}
        self.expected = {}
        self.identity = {}
        self.pins = {}
        self.allnets = defaultdict(list)
        missing = sorted({v[0] for v in doc["parts"].values() if v[0] not in cards})
        if missing:
            raise Issue("PART", "parts", "未取得器件 " + ", ".join(missing), "导入原生证据或提供独立测量包")
        for r, row in sorted(doc["parts"].items(), key=lambda item: number_key(item[0])):
            exact(text(r) and not any(s in r for s in ("@", ".", "__")), "REF", r, "需要唯一的物理位号")
            c = cards[row[0]]
            exact(
                isinstance(row, list)
                and len(row) in (2, 3)
                and (len(row) == 3 or isinstance(row[1], dict)),
                "ROW",
                r,
                "逐脚表格式错误",
            )
            table = row[1] if len(row) == 2 else dict(zip(["1", "2"], row[1:], strict=True))
            ns = [p["pinNumber"] for u in c["units"] for p in u["pins"]]
            exact(
                ns and len(ns) == len(set(ns)) and set(ns) == set(table),
                "PIN_SET",
                r,
                "物理脚缺失、重复或多余",
            )
            exact(
                all(c.get(a) for a in ("deviceUuid", "libraryUuid", "footprint"))
                and len({u["unit"] for u in c["units"]}) == len(c["units"]),
                "IDENTITY",
                r,
                "器件身份或单元标识缺失",
            )
            self.identity[r] = [
                c["deviceUuid"],
                c["libraryUuid"],
                c["footprint"],
                c.get("footprintUuid"),
                c["model"],
                c["value"],
            ]
            for i, u in enumerate(c["units"], 1):
                k = r if len(c["units"]) == 1 else r + "@" + str(i)
                self.units[k] = u
                self.card[k] = c
                self.tables[k] = {}
                for p in u["pins"]:
                    n = p["pinNumber"]
                    net = table[n]
                    exact(
                        text(net)
                        and net.upper() not in ("?", "NC", "OPEN", "N/C", "$")
                        and (not net.startswith("!") or net in ("!NC", "!OPEN")),
                        "PIN_STATE",
                        r + "." + n,
                        "不明确的引脚状态",
                    )
                    self.tables[k][n] = net
                    self.expected[r + "." + n] = net
                    self.pins[r + "." + n] = k
                    if not net.startswith("!"):
                        self.allnets[net].append(k + "." + n)
        self.digest = signature([doc, self.card])
        self.active = set(doc.get("scope", self.units))
        exact(self.active and self.active <= self.units.keys(), "SCOPE", "scope", "空范围或未知单元")
        self.nets = defaultdict(set)
        self.by = {k: set() for k in self.active}
        for n, ps in self.allnets.items():
            keys = {p.rsplit(".", 1)[0] for p in ps}
            if n.startswith("$"):
                exact(
                    len(ps) > 1 and (keys <= self.active or not keys & self.active),
                    "ANONYMOUS",
                    n,
                    "匿名网不完整",
                )
            for k in keys & self.active:
                self.nets[n].add(k)
                self.by[k].add(n)
        self.pages = {}
        pageNames = set()
        core = {}
        for p in doc["pages"]:
            fields(p, "id title cores zones paper interfaces crossPage style owners", "pages")
            z = p["id"]
            page_zones = p.get("zones")
            if page_zones is not None:
                exact(
                    isinstance(page_zones, dict)
                    and page_zones
                    and all(text(zt) and isinstance(zm, list) and zm for zt, zm in page_zones.items()),
                    "PAGE",
                    z,
                    "页面 zones 必须为非空 {区域名: [位号...]} 映射",
                )
            page_cores = p.get("cores")
            if not page_cores and page_zones:
                seen_c = set()
                page_cores = []
                for zm in page_zones.values():
                    for k in zm:
                        if k not in seen_c:
                            seen_c.add(k)
                            page_cores.append(k)
            exact(
                re.fullmatch("[A-Za-z0-9_-]+", z)
                and z.casefold() not in pageNames
                and not re.fullmatch(r"(?i:con|prn|nul|aux|com[1-9]|lpt[1-9])", z)
                and text(p["title"])
                and page_cores,
                "PAGE",
                z,
                "页面标识、标题或核心无效",
            )
            exact(p.get("paper", doc.get("paper", "auto")) in ("auto", "A4", "A3"), "PAPER", z, "未知图幅")
            pageNames.add(z.casefold())
            self.pages[z] = p
            for k in page_cores:
                exact(k in self.active and k not in core, "CORE", k, "核心单元不存在或重复")
                core[k] = z
        exact(core, "PAGE", "pages", "缺少核心声明")
        self.owner = {}
        self.warnings = []
        self.reasons = {}
        self.core = core
        parent = {k: k for k in self.active}

        def find(k):
            while k != parent[k]:
                parent[k] = parent[parent[k]]
                k = parent[k]
            return k

        def join(g):
            seq = sorted(g)
            for k in seq[1:]:
                parent[find(k)] = find(seq[0])

        for n, g in self.nets.items():
            if n.startswith("$"):
                join(g)
        for k, p in doc.get("owners", {}).items():
            exact(
                k in self.active
                and p in self.pins
                and self.pins[p] in self.active
                and k != self.pins[p]
                and self.expected[p] in self.by[k],
                "OWNER",
                k,
                "指定端子未连接到该外围",
            )
            self.owner[k] = p
            join([k, self.pins[p]])
        bundles = defaultdict(list)
        for k in sorted(self.active, key=number_key):
            bundles[find(k)].append(k)
        self.where = {}
        pending = []
        for members in bundles.values():
            seeds = {core[k] for k in members if k in core}
            exact(len(seeds) <= 1, "CUT", ",".join(members), "匿名通路或指定归属跨页冲突")
            if not seeds:
                pending.append(members)
                continue
            for k in members:
                self.where[k] = next(iter(seeds))
                self.reasons[k] = "core" if k in core else "attached"
        load = Counter(self.where.values())
        anchors = defaultdict(lambda: defaultdict(list))
        for k, z in core.items():
            for p, n in self.tables[k].items():
                if not n.startswith("!"):
                    anchors[n][z].append(ref(k) + "." + p)
        supplyCount = Counter()

        def weight(g):
            ns = set.union(*(self.by[k] for k in g))
            return (not bool(ns - self.rails), -len(g), -len(ns), number_key(g[0]))

        for g in sorted(pending, key=weight):
            ns = set.union(*(self.by[k] for k in g))
            supply = sorted(ns & (self.rails - self.returns))
            scores = Counter()
            for n in sorted(ns - self.returns):
                for z, pp in anchors[n].items():
                    scores[z] += (1 if n in self.rails else 24) * (1 + min(len(pp), 8) / 20)
                if n not in self.rails:
                    for k in sorted(self.nets[n]):
                        if k in self.where:
                            scores[self.where[k]] += 5 / len(self.nets[n])
            if supply and not ns - self.rails:
                n = supply[0]
                for z, pp in anchors[n].items():
                    scores[z] += (1 + len(pp)) / (1 + supplyCount[z, n])
            z = min(self.pages, key=lambda s: (-scores[s], load[s], s))
            load[z] += len(g)
            for k in g:
                self.where[k] = z
                self.reasons[k] = "electrical" if scores[z] else "uncertain"
                if not scores[z]:
                    self.warnings.append(["待确认分页", k, z])
                if (
                    len(self.by[k]) == 2
                    and self.card[k]["kind"] == "C"
                    and supply
                    and self.by[k] & self.returns
                    and supply[0] in self.by[k]
                ):
                    n = supply[0]
                    choices = anchors[n][z]
                    allpins = sum(anchors[n].values(), [])
                    if choices:
                        target = choices[supplyCount[z, n] % len(choices)]
                        self.owner[k] = target
                        if len(allpins) > 1:
                            self.warnings.append(["推测归属", k, target])
                            self.reasons[k] = dict(
                                rule="shared supply, pin count and load", alternatives=allpins
                            )
                        supplyCount[z, n] += 1
        self.members = {z: [k for k in self.units if self.where.get(k) == z] for z in self.pages}
        self.links = {n: sorted({self.where[k] for k in keys}) for n, keys in self.nets.items()}
        self.bus_families = defaultdict(list)
        for n in sorted(self.nets):
            if n in self.rails or n.startswith("$"):
                continue
            token = n.split("/")[0]
            family = re.sub(r"(?<=[A-Za-z])\d+(?=_|$)", "[]", token)
            for match in reversed(list(re.finditer(r"[PN](?=_|$)", family))):
                j = match.start()
                if (
                    "[]" not in family
                    and (family[:j] + ("P" if family[j] == "N" else "N") + family[j + 1 :]) in self.nets
                ):
                    family = family[:j] + "±" + family[j + 1 :]
                    break
            if family != token:
                self.bus_families[family].append(n)
        self.bridges = doc.get("shorts", [])

    def analysis(self):
        from semantics import pin_semantics

        return dict(
            format="schematic.board/8",
            source=self.digest,
            counts=dict(
                physical=len(self.identity),
                symbols=len(self.units),
                pins=len(self.expected),
                connected=sum(len(v) for v in self.allnets.values()),
                nets=len(self.allnets),
                anonymous=sum(n.startswith("$") for n in self.allnets),
                nc=list(self.expected.values()).count("!NC"),
                active=len(self.active),
                pages=len(self.pages),
            ),
            pages=self.members,
            assignment=self.reasons,
            owners=self.owner,
            warnings=self.warnings,
            shorts=self.bridges,
            busFamilies={f: ns for f, ns in self.bus_families.items() if len(ns) > 1},
            interfaces={n: v for n, v in self.links.items() if len(v) > 1},
            categories={k: pin_semantics(c, self.semantics_overrides.get(ref(k)))["category"] for k, c in self.card.items()},
        )
