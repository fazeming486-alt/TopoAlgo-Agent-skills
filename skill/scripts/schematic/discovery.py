"""Connectivity-only decomposition. No coordinates, reference pages, or previous candidate input."""

from collections import Counter, defaultdict
from itertools import combinations

from catalogue import number_key
from circuit import fields, require, strings
from inverting import detect
from layout import topology
from semantics import pin_semantics

PASSIVE = {"diode", "resistor", "capacitor", "inductor"}
SUPPLY = {"supply", "negative-supply"}


class TerminalGraph:
    def __init__(self, spec, cards, overrides=None):
        self.spec = spec
        self.it = spec["intent"]
        self.overrides = overrides or {}
        self.semantics = {r: pin_semantics(c, self.overrides.get(r)) for r, c in cards.items()}
        self.styles = {r: v.get("style", "auto") for r, v in self.overrides.items()}
        self.kind = {r: c["category"] for r, c in self.semantics.items()}
        self.nets = topology(spec)
        self.physical = {}
        self.by = defaultdict(set)
        self.fan = defaultdict(list)
        self.ports = defaultdict(dict)
        self.pair = defaultdict(list)
        self.roles = {}
        self.cards = cards
        self.rails = set(self.it["rails"])
        self.gnd = set(self.it["returns"])
        for pin, n in self.nets.items():
            r, q = pin.split(".")
            ref = r.split("__")[0]
            self.physical[pin] = ref
            self.fan[n].append(pin)
            self.by[ref].add(n)
            self.ports[ref][pin] = n
            self.roles[pin] = self.semantics[ref]["pins"][q]
        for r, ns in self.by.items():
            if len(ns) == 2 and self.kind[r] in PASSIVE:
                self.pair[frozenset(ns)].append(r)
        self.cores = {r for r in cards if self.kind[r] not in PASSIVE | {"switch", "crystal"}}
        self.loops = detect(spec)
        self.power = []
        self.ldos = []
        self.complex_regulators = []
        self.dac = []
        self.cascade = None
        self.groups = []
        self.details = {}
        self.cuts = set(self.it["interfaces"])
        self.motifs = []
        self.paths = []
        self.series = {}

    def between(self, a, b):
        return self.pair.get(frozenset((a, b)), [])

    def other(self, r, n):
        (a,) = self.by[r] - {n}
        return a

    def pins(self, r, n):
        return [p for p, v in self.ports[r].items() if v == n]

    def of(self, kind):
        return sorted((r for r in self.kind if self.kind[r] == kind), key=number_key)

    def at(self, n):
        return {self.physical[p] for p in self.fan[n]}

    def assign(self, r, q, why, choices=()):
        if r in self.details:
            return
        if q not in self.nets or self.nets[q] not in self.by[r]:
            raise ValueError(("unconnected owner", r, q))
        self.it["pinOwners"][r] = q
        self.details[r] = dict(
            owner=q,
            status="inferred" if len(choices) > 1 else "topology",
            reason=why,
            alternatives=[k for k in choices if k != q],
        )

    def hint(self, doc):
        hints = doc.get("hints", {})
        fields(hints, "inputs outputs channels shared framing", "hints")
        for k in ["inputs", "outputs"]:
            names = strings(hints.get(k, []), "hints." + k)
            invalid = set(names) - set(self.it["signals"])
            require(
                not invalid,
                "ENDPOINT",
                "hints." + k,
                "不是已连接的实名信号 " + str(sorted(invalid)),
                "填写信号网络名，勿指定匿名网或供电",
            )
        require(
            not set(hints.get("inputs", [])) & set(hints.get("outputs", [])),
            "ENDPOINT",
            "hints",
            "输入输出重复",
            "核对起点与终点",
        )
        self.framing = hints.get("framing", "mixed")
        require(
            self.framing in ("mixed", "boxed", "open"),
            "FRAMING",
            "hints.framing",
            "未知分区样式",
            "使用 mixed、boxed 或 open",
        )
        self.shared = set(strings(hints.get("shared", []), "hints.shared"))
        require(
            all(
                self.kind.get(r) == "capacitor"
                and r not in self.it["pinOwners"]
                and len(self.by[r]) == 2
                and self.by[r] <= self.rails
                for r in self.shared
            ),
            "CONFLICT",
            "hints.shared",
            "公共滤波和专属归属冲突或跨接非供电网络",
            "仅列出两端在供电域的公共电容",
        )
        self.hints = hints
        self.it["endpoints"] = hints.get("inputs", []) + hints.get("outputs", [])
        self.hinted = bool(doc.get("zones"))
        self.bound = {}
        for z, row in doc.get("zones", {}).items():
            for r in row if isinstance(row, list) else row["parts"]:
                self.bound[r] = z
        for r, q in self.it["pinOwners"].items():
            self.details[r] = dict(owner=q, status="confirmed", reason="Agent 指定物理脚", alternatives=[])
        channels = hints.get("channels", [])
        require(
            isinstance(channels, list), "CHANNEL", "hints.channels", "需要分组数组", "用位号列表的数组表示"
        )
        for group in channels:
            rs = strings(group, "hints.channels")
            require(
                len(rs) > 1 and set(rs) <= self.kind.keys(),
                "CHANNEL",
                "hints.channels",
                "位号错误或单个成员",
                "列出本通道的物理位号",
            )
            self.groups.append(rs)

    def motif_discovery(self):
        from series_parallel import find_parallel_groups, find_series_chains

        for grp in find_parallel_groups(self.nets):
            self.motifs.append(dict(kind="parallel", nets=grp["endpoints"], members=grp["members"]))
        for ch in find_series_chains(self.nets, rails=self.rails):
            self.motifs.append(
                dict(
                    kind="series",
                    node=ch["junctions"][0] if len(ch["junctions"]) == 1 else ch["junctions"],
                    members=ch["members"],
                    endpoints=ch["endpoints"],
                )
            )
        for n, pins in self.fan.items():
            if n in self.rails:
                continue
            legs = sorted(
                (r for r in self.at(n) if self.kind[r] in PASSIVE and len(self.by[r]) == 2), key=number_key
            )
            for r, s in combinations(legs, 2):
                ends = {self.other(k, n) for k in [r, s]}
                if len(ends) < 2 or not ends & self.rails:
                    continue
                types = {self.kind[k] for k in [r, s]}
                if types == {"resistor"}:
                    label = "divider" if ends <= self.rails else "bias"
                elif types == {"capacitor", "resistor"}:
                    label = "rc"
                else:
                    continue
                self.motifs.append(dict(kind=label, node=n, members=[r, s]))
        for r, v in self.semantics.items():
            for qs in v["differential"]:
                self.motifs.append(dict(kind="differential", pins=[r + "." + q for q in qs]))
        for loop in self.loops:
            a, b = loop["output"], loop["sense"]
            ns, no = self.nets[b], self.nets[a]
            arms = []
            for mid in sorted(self.fan.keys() - self.rails - {ns, no}):
                for x in self.between(ns, mid):
                    for y in self.between(mid, no):
                        arms.append([y, x])
            self.motifs.append(
                dict(
                    kind="feedback",
                    **loop,
                    seriesArms=arms,
                    inputs=sorted(self.at(ns) - set(loop["parallel"]) - {self.physical[b]}),
                )
            )

    def discover_power(self):
        buck_candidates = [
            k
            for k in sorted(self.kind)
            if self.kind[k] == "buck"
            or (
                self.kind[k] in ("unknown", "ldo")
                and any(self.roles[q] == "switch-node" for q in self.ports[k])
                and any(self.roles[q] == "feedback" for q in self.ports[k])
            )
        ]
        for k in buck_candidates:
            sw = {self.nets[q] for q in self.ports[k] if self.roles[q] == "switch-node"}
            hi = self.by[k] & (self.rails - self.gnd)
            if len(sw) != 1 or len(hi) != 1:
                continue
            sw_net = next(iter(sw))
            coils = [r for r in self.of("inductor") if sw_net in self.by[r] and len(self.by[r]) == 2]
            if len(coils) != 1:
                continue
            l = coils[0]
            low = self.other(l, sw_net)
            high = next(iter(hi))
            if low not in self.rails:
                continue
            self.power.append((k, l, high, low))
            self.paths.append([k, l])
            self.motifs.append(dict(kind="power-train", input=high, output=low, core=k, inductor=l))
        from power_ldo import discover_ldo

        self.standalone_bridges = []
        self.cascade = self.find_bridge()
        if self.cascade:
            self.paths.extend(self.cascade["paths"])
            self.motifs.append(dict(kind="half-bridge", members=self.cascade["core"]))
            self.groups.append(self.cascade["core"] + sum(self.cascade["parallelGroups"], []))
        else:
            from power_bridge import discover_half_bridge

            seen_hb = set()
            for drv in self.of("driver"):
                fets = [f for f in self.of("fet") if f not in seen_hb]
                for q_a, q_b in combinations(fets, 2):
                    hb = discover_half_bridge(self, [drv, q_a, q_b])
                    if not hb:
                        continue
                    vcc_ns = {
                        self.nets[p]
                        for p in self.ports[drv]
                        if self.roles[p] in SUPPLY and self.nets[p] in self.rails - self.gnd
                    }
                    sw = hb["sw"]
                    coils = [
                        r
                        for r in self.at(sw) & set(self.of("inductor"))
                        if self.other(r, sw) not in self.gnd
                    ]
                    vout_ns = {
                        self.other(r, sw) for r in coils if self.other(r, sw) in self.rails - self.gnd
                    }
                    self.standalone_bridges.append(
                        dict(
                            hb,
                            vccNet=sorted(vcc_ns)[0] if len(vcc_ns) == 1 else None,
                            voutNets=sorted(vout_ns),
                        )
                    )
                    self.motifs.append(dict(kind="half-bridge", members=hb["core"]))
                    self.groups.append(list(hb["core"]))
                    seen_hb.update(hb["core"])
                    break
        seen_ldos = {x[0] for x in self.power}
        for k in sorted(self.kind):
            if k in seen_ldos or self.kind[k] not in ("ldo", "buck"):
                continue
            info = discover_ldo(self, members=[r for r in self.kind if r not in seen_ldos])
            if info and info["core"] == k:
                self.ldos.append(info)
                self.paths.append([k])
                self.motifs.append(dict(kind="ldo-regulator", input=info["input"], output=info["output"], core=k))
                seen_ldos.add(k)
            elif self.kind[k] == "ldo":
                # Complex multi-pin LDO (e.g. LT3042, TLV76701): track IN/OUT rails so bypass caps still cluster cleanly.
                import re as _re
                names = {
                    str(p.get("pinNumber")): str(p.get("pinName") or "").upper()
                    for u in self.cards[k].get("units", [{"pins": []}])
                    for p in u.get("pins", [])
                }
                in_ns = {n for q, n in self.ports[k].items() if n not in self.gnd and _re.fullmatch(r"(?:A|P)?V?IN(?:_\d+|\d*)", names.get(q.split(".")[1], ""))}
                out_ns = {n for q, n in self.ports[k].items() if n not in self.gnd and n not in in_ns and _re.fullmatch(r"V?OUT(?:S|\d*)|SNS|VO\d*", names.get(q.split(".")[1], ""))}
                if in_ns or out_ns:
                    self.complex_regulators.append(dict(core=k, rails=sorted(in_ns | out_ns), inputs=sorted(in_ns), outputs=sorted(out_ns)))

    def find_bridge(self):
        def link(a, b):
            return [
                r
                for r in self.of("resistor")
                if any(
                    self.by[r] == {n, m}
                    for n in self.by[a] - self.rails
                    for m in self.by[b] - self.rails
                    if m != n
                )
            ]

        for high, low in combinations(self.of("fet"), 2):
            if len(self.of("driver")) != 1 or len(self.of("logic")) != 1:
                continue
            logic = self.of("logic")[0]
            driver = self.of("driver")[0]

            def node(r, role):
                ns = {n for p, n in self.ports[r].items() if self.roles[p] == role}
                return next(iter(ns)) if len(ns) == 1 else None

            if node(high, "drain") == node(low, "source"):
                high, low = low, high
            mid = node(high, "source")
            if not mid or mid != node(low, "drain"):
                continue
            hi = node(high, "drain")
            lo = node(low, "source")
            coils = [r for r in self.of("inductor") if mid in self.by[r]]
            if len(coils) != 1 or not {hi, lo} <= self.rails:
                continue
            coil = coils[0]
            out = self.other(coil, mid)
            groups = [self.between(hi, lo), self.between(out, lo)]
            links = link(logic, driver)
            inputs = [
                r
                for r in self.of("resistor")
                if self.by[r] & self.by[logic] - self.rails and self.by[r] & set(self.it["signals"])
            ]
            if not all(groups) or len(inputs) != 1 or len(links) != 2:
                continue
            paths = []
            for i, k in enumerate([high, low]):
                gates = link(driver, k)
                if not gates:
                    break
                control = "HIN" if not i else "LIN"
                names = {
                    p["pinNumber"]: p["pinName"].upper()
                    for u in self.cards[driver]["units"]
                    for p in u["pins"]
                }
                selected = [
                    r
                    for r in links
                    if any(
                        names[p.split(".")[1]] == control and v in self.by[r]
                        for p, v in self.ports[driver].items()
                    )
                ]
                if len(selected) != 1:
                    break
                paths.append(([] if i else inputs) + [logic, selected[0], driver, gates[0], k, coil])
            if len(paths) != 2:
                continue
            doms = [
                dict(supply=n, returnNet=self.it["rails"][-1])
                for n in self.it["rails"]
                if n not in {hi, lo} | self.gnd
            ]
            doms.append(dict(supply=hi, returnNet=lo))
            return dict(
                core=[logic, driver, high, low, coil], parallelGroups=groups, paths=paths, railDomains=doms
            )

    def split_interfaces(self):
        # Identify named inter-core links before computing connected components.
        def cut(n):
            if n in self.it["signals"]:
                self.cuts.add(n)

        if self.hinted:
            return
        for r in self.of("controller"):
            for p, n in self.ports[r].items():
                if n in self.rails:
                    continue
                others = self.at(n) - {r}
                for k in others:
                    if k in self.cores:
                        cut(n)
                    elif self.kind[k] in PASSIVE and len(self.by[k]) == 2:
                        v = self.other(k, n)
                        if v not in self.rails and (self.at(v) & self.cores) - {r}:
                            cut(n)
        for r in self.of("dac"):
            for pin, n in self.ports[r].items():
                if n not in self.it["signals"]:
                    continue
                if self.roles[pin] == "output":
                    cut(n)
                legs = [k for k in self.at(n) if self.kind[k] == "resistor" and self.by[k] & self.rails]
                if legs:
                    cut(n)
        for r in self.of("connector") + self.of("usb") + self.of("transceiver"):
            for _, n in self.ports[r].items():
                if n in self.rails or n not in self.it["signals"]:
                    continue
                if any(k in self.cores and k != r for k in self.at(n)):
                    cut(n)
        for loop in self.loops:
            n = self.nets[loop["output"]]
            ref = self.physical[loop["output"]]
            if len(self.semantics[ref]["channels"]) > 1 and len(self.cards[ref]["units"]) == 1:
                if self.at(n) - set(loop["parallel"]) - {ref} and n not in self.rails:
                    cut(n)
        self.it["interfaces"] = sorted(self.cuts)

    def assign_nonrails(self):
        # Keep a local series/shunt termination, differential bias, or protection device with its core at an interface cut.
        for r in self.of("resistor") + self.of("capacitor"):
            ns = self.by[r]
            if len(ns) == 2 and ns <= self.cuts and not (ns & self.rails):
                owners = [
                    k
                    for k in sorted(self.cores, key=number_key)
                    if self.kind[k] != "connector"
                    and ns <= self.by[k]
                    and self.bound.get(k) == self.bound.get(r)
                ]
                if len(owners) == 1:
                    self.groups.append([r, owners[0]])
            elif not self.hinted and len(ns) == 2 and len(ns & self.cuts) == 1 and len(ns & self.rails) == 1:
                cut_net = next(iter(ns & self.cuts))
                owners = [
                    k
                    for k in sorted(self.cores, key=number_key)
                    if self.kind[k] != "connector"
                    and cut_net in self.by[k]
                    and self.bound.get(k) == self.bound.get(r)
                ]
                if len(owners) == 1:
                    self.groups.append([r, owners[0]])
                elif len(owners) > 1 and not any(
                    self.kind[k] in ("controller", "sensor", "encoder", "dac") for k in owners
                ):
                    best = max(
                        owners,
                        key=lambda k: (
                            any(self.roles[p] == "enable" for p in self.pins(k, cut_net)),
                            len(self.pins(k, cut_net)),
                            -owners.index(k),
                        ),
                    )
                    self.groups.append([r, best])
            elif not self.hinted and len(ns) == 2 and len(ns & self.cuts) == 1 and not (ns & self.rails):
                cut_net = next(iter(ns & self.cuts))
                other_net = next(iter(ns - self.cuts))
                if other_net.startswith("$") and not (self.at(other_net) & self.cores):
                    owners = [
                        k
                        for k in sorted(self.cores, key=number_key)
                        if self.kind[k] != "connector"
                        and cut_net in self.by[k]
                        and self.bound.get(k) == self.bound.get(r)
                    ]
                    if owners:
                        best = max(
                            owners,
                            key=lambda k: (
                                any(self.roles[p] in ("output", "input") for p in self.pins(k, cut_net)),
                                len(self.ports[k]),
                                -owners.index(k),
                            ),
                        )
                        self.groups.append([r, best])
        for r in self.of("diode"):
            ns = self.by[r]
            sig_ns = ns - self.rails
            if len(ns) >= 3 and len(sig_ns) >= 2 and sig_ns <= self.cuts:
                owners = [
                    k
                    for k in sorted(self.cores, key=number_key)
                    if self.kind[k] != "connector"
                    and sig_ns <= self.by[k]
                    and self.bound.get(k) == self.bound.get(r)
                ]
                if len(owners) == 1:
                    self.groups.append([r, owners[0]])
                elif len(owners) > 1:
                    usb_owners = [k for k in owners if self.kind[k] == "usb"]
                    if len(usb_owners) == 1:
                        self.groups.append([r, usb_owners[0]])
        for device in self.of("adjuster"):
            for n in sorted(self.by[device] - self.rails):
                for leg in self.at(n):
                    if self.kind[leg] != "resistor" or len(self.by[leg]) != 2:
                        continue
                    v = self.other(leg, n)
                    if v in self.cuts:
                        shunts = [
                            r for r in self.at(v) if self.kind[r] == "capacitor" and self.by[r] & self.gnd
                        ]
                        if len(shunts) == 1:
                            self.groups.append([device, leg, shunts[0]])
        for k in self.of("controller") + self.of("sensor") + self.of("encoder"):
            for pin, n in self.ports[k].items():
                if n in self.rails:
                    continue
                for r in sorted(self.at(n) - {k}, key=number_key):
                    if (
                        self.kind[r] not in {"resistor", "capacitor", "switch"}
                        or not self.by[r] & self.rails
                    ):
                        continue
                    if self.bound.get(k) != self.bound.get(r):
                        continue
                    if self.kind[k] == "controller":
                        if n in self.cuts or self.at(n) & self.cores != {k}:
                            continue
                        self.assign(r, pin, "核心信号脚的独立偏置或开关支路")
                    elif n in self.cuts and not self.hinted:
                        self.groups.append([r, k])

    def assign_rails(self):
        caps = self.of("capacitor")
        for n in self.it["rails"]:
            if n in self.gnd:
                continue
            legs = [
                r
                for r in caps
                if r not in self.shared
                and r not in self.details
                and n in self.by[r]
                and self.by[r] & self.gnd
            ]
            if not legs:
                continue
            eligible = []
            for p in self.fan[n]:
                r = self.physical[p]
                if self.roles[p] not in SUPPLY or self.kind[r] not in {
                    "sensor",
                    "controller",
                    "display",
                    "dac",
                    "opamp",
                    "transceiver",
                    "usb",
                }:
                    continue
                if self.kind[r] == "opamp" and len(self.cards[r]["units"]) != 1:
                    continue
                eligible.append(p)
            converters = [(k, l) for k, l, a, b in self.power if n in (a, b)]

            # Reserve a bulk and a bypass element per conversion terminal when available.
            def priority(r):
                v = self.cards[r]["value"].lower().replace("μ", "u").replace("µ", "u")
                import re

                m = re.search(r"(?<![a-z0-9.])([\d.]+)\s*([unp]?)f(?![a-z0-9])", v)
                return float(m[1]) * {"u": 1, "n": 0.001, "p": 1e-6, "": 1e6}[m[2]] if m else 0

            def available(r, k):
                return self.bound.get(r) == self.bound.get(k)

            def pick_rail_bank(selected, keep_all, peer_count):
                if keep_all or not peer_count:
                    return list(selected)
                quota = max(1, len(selected) - peer_count)
                ranked = sorted(selected, key=priority, reverse=True)
                max_pri = priority(ranked[0])
                min_pri = priority(ranked[-1])
                if max_pri > min_pri:
                    bulk = [r for r in ranked if priority(r) > min_pri]
                    return bulk[:quota]
                return ranked[:1]

            for k, l in converters:
                selected = [r for r in legs if available(r, k)]
                if not selected:
                    continue
                if not eligible or self.bound.get(k):
                    bank = selected
                else:
                    bank = [max(selected, key=priority)]
                    other = [r for r in selected if r not in bank]
                    if other:
                        bank.append(min(other, key=priority))
                self.groups.append([k, l] + bank)
                self.motifs.append(dict(kind="local-rail", members=bank, net=n, core=k))
                for r in bank:
                    legs.remove(r)
            bridges_on_rail = [hb for hb in getattr(self, "standalone_bridges", ()) if n == hb.get("vccNet")]
            reg_specs = [
                (ldo["core"], [ldo["input"], ldo["output"]], ldo["adjParts"])
                for ldo in self.ldos
            ] + [
                (reg["core"], reg["rails"], [])
                for reg in getattr(self, "complex_regulators", ())
            ]
            eligible_cores = {self.physical[q] for q in eligible}
            bridge_cores = {hb["driver"] for hb in bridges_on_rail}
            claimed_reg_cores = set()
            for k, reg_rails, extra in reg_specs:
                if n not in reg_rails:
                    continue
                selected = [r for r in legs if available(r, k)]
                if not selected:
                    continue
                other_reg_cores = {
                    rc for rc, rr, _ in reg_specs if rc != k and n in rr and available(selected[0], rc)
                } - claimed_reg_cores
                peer_cores = (eligible_cores | bridge_cores | other_reg_cores) - {k}
                keep_all = self.bound.get(k) is not None or not peer_cores
                bank = pick_rail_bank(selected, keep_all, len(peer_cores))
                claimed_reg_cores.add(k)
                self.groups.append([k] + extra + bank)
                self.motifs.append(dict(kind="local-rail", members=bank, net=n, core=k))
                for r in bank:
                    legs.remove(r)
            for hb in getattr(self, "standalone_bridges", ()):
                targets = [(hb["hiBus"], hb["high"], True)]
                if hb.get("vccNet"):
                    targets.append((hb["vccNet"], hb["driver"], False))
                for vn in hb.get("voutNets", ()):
                    targets.append((vn, hb["high"], False))
                for rail_net, anchor, bulk_only in targets:
                    if n != rail_net:
                        continue
                    selected = [r for r in legs if available(r, anchor)]
                    if not selected:
                        continue
                    keep_all = self.bound.get(anchor) is not None or not eligible_cores or bulk_only
                    bank = pick_rail_bank(selected, keep_all, len(eligible_cores))
                    self.groups.append([anchor] + bank)
                    self.motifs.append(dict(kind="local-rail", members=bank, net=n, core=anchor))
                    for r in bank:
                        legs.remove(r)
            for k in sorted(eligible_cores):
                if self.kind.get(k) != "usb":
                    continue
                rail_pins_k = [q for q in eligible if self.physical[q] == k]
                if len(rail_pins_k) < 2:
                    continue
                selected = [r for r in legs if available(r, k)]
                if not selected:
                    continue
                peer_cores = (eligible_cores | bridge_cores) - {k}
                keep_all = self.bound.get(k) is not None or not peer_cores
                bank = pick_rail_bank(selected, keep_all, len(peer_cores))
                self.groups.append([k] + bank)
                self.motifs.append(dict(kind="local-rail", members=bank, net=n, core=k))
                for r in bank:
                    legs.remove(r)
            assigned = Counter(self.physical[q] for q in self.it["pinOwners"].values() if self.nets[q] == n)
            for r in sorted(legs, key=lambda r: -priority(r)):
                candidates = [q for q in eligible if available(r, self.physical[q])]
                if not candidates:
                    if not self.hinted and not converters:
                        self.details[r] = dict(
                            status="unresolved",
                            reason="只有电源和回流证据，保留公共滤波支路",
                            alternatives=[],
                        )
                    continue
                if all(
                    assigned[self.physical[q]] and self.kind[self.physical[q]] == "sensor"
                    for q in candidates
                ) and all(
                    any(
                        self.physical[v] == self.physical[q]
                        and self.nets[v] == n
                        and self.details[a]["status"] == "confirmed"
                        for a, v in self.it["pinOwners"].items()
                    )
                    for q in candidates
                ):
                    self.details[r] = dict(
                        status="unresolved",
                        reason="供电外围均已指定，其余保留公共滤波",
                        alternatives=candidates,
                    )
                    continue

                def balance(q):
                    k = self.physical[q]
                    capacity = 2 if self.kind[k] == "controller" else 1
                    pmeta = next(
                        p
                        for u in self.cards[k]["units"]
                        for p in u["pins"]
                        if p["pinNumber"] == q.split(".")[1]
                    )
                    pname = pmeta["pinName"].upper()
                    deprioritize = (
                        (self.roles[q] == "supply" and self.kind[k] == "sensor" and "IO" in pname)
                        or (
                            self.kind[k] == "controller"
                            and any(tok in pname for tok in ("VDDA", "VREF", "VBAT", "VDDIO"))
                        )
                    )
                    return (
                        assigned[k] / capacity,
                        -capacity,
                        deprioritize,
                        -float(pmeta.get("y", 0)) if self.kind[k] == "controller" else 0,
                        number_key(q),
                    )

                pin = min(candidates, key=balance)
                k = self.physical[pin]
                self.assign(
                    r,
                    pin,
                    "同域供电脚按已分配数量与容量分配，需复核"
                    if len(candidates) > 1
                    else "同功能域唯一可连接供电脚",
                    candidates,
                )
                assigned[k] += 1

    def update(self, doc):
        self.hint(doc)
        self.motif_discovery()
        for loop in self.loops:
            self.groups.append([self.physical[loop["output"]], *loop["parallel"]])
        self.discover_power()
        self.split_interfaces()
        self.assign_nonrails()
        self.assign_rails()
        self.it["inferred"] = {k: v for k, v in self.details.items() if v["status"] == "inferred"}
        self.it["frameStyle"] = self.framing
        self.it["associations"] = self.groups
        return self

    def describe(self, zones):
        paths = list(self.paths)
        # Named input taps and higher level functional pathways.
        endpoints = self.hints.get("inputs", []) + self.hints.get("outputs", [])
        traces = []
        for v in self.loops:
            n = self.nets[v["sense"]]
            out = self.nets[v["output"]]
            refs = self.at(n) - set(v["parallel"]) - {self.physical[v["output"]]}
            traces.append(
                dict(kind="analog", start=n, end=out, via=sorted(refs), pins=[v["sense"], v["output"]])
            )
        from automatic import local_spec
        from inverting import compose_chain

        for z in self.it["roles"]:
            sub = local_spec(self.spec, z)
            loops = detect(sub)
            if not loops:
                continue
            chain = compose_chain(sub, loops, self.hints.get("inputs", []))
            if chain:
                for stage in chain["stages"]:
                    self.motifs.append(
                        dict(
                            kind="summing" if stage["legs"] else "gain",
                            core=stage["core"],
                            inputs=[stage["inputs"], *stage["legs"]],
                        )
                    )
                    if stage.get("outer"):
                        self.motifs.append(
                            dict(
                                kind="outer-feedback",
                                start=stage["outer"],
                                target=stage["core"],
                                via=stage["via"],
                            )
                        )
                paths.extend(chain.get("paths", []))
        for a in self.hints.get("inputs", []):
            for b in self.hints.get("outputs", []):
                trail = self.trace(a, b)
                require(
                    trail,
                    "PATH",
                    "hints",
                    f"{a} 与 {b} 之间没有可追踪的信号通路",
                    "核对信号端点和逐脚连接，不通过电源轨连接信号",
                )
                traces.append(dict(kind="declared", start=a, end=b, via=trail))
        from topology_guide import advise_board

        advice = advise_board(self, zones)
        return dict(
            format="schematic.analysis/7",
            components=self.semantics,
            structures=self.motifs,
            loops=self.loops,
            ownership=self.details,
            interfaces=sorted(self.cuts),
            paths=paths,
            flow=traces,
            endpoints=endpoints,
            zones={k: v["parts"] for k, v in zones.items()},
            missing=[k for k, v in self.details.items() if v["status"] == "unresolved"],
            inferred=sorted(self.it["inferred"]),
            topologyAdvice=advice,
        )

    def trace(self, start, end):
        from collections import deque

        queue = deque([(start, [])])
        seen = {start}
        while queue:
            n, path = queue.popleft()
            if n == end:
                return path
            for r in sorted(self.at(n), key=number_key):
                ns = self.by[r] - self.rails
                if self.kind[r] == "opamp":
                    ns = {
                        self.nets[t["output"]]
                        for t in self.loops
                        if self.nets[t["sense"]] == n and self.physical[t["output"]] == r
                    }
                for v in sorted(ns - seen):
                    seen.add(v)
                    queue.append((v, path + [r]))
        return []


def policies(g, spec, members, loops):
    refs = set(members)
    local = spec["intent"]["pinOwners"]
    if g.cascade and set(g.cascade["core"]) <= refs:
        return (
            "bridge",
            "多级驱动与功率变换",
            dict(**g.cascade, stages=[dict(kind="signal", members=members)]),
        )
    cores = refs & g.cores
    if len(cores) == 1:
        k = next(iter(cores))
        kind = g.kind[k]
        from power_ldo import discover_ldo

        ldo_info = discover_ldo(g, members)
        if ldo_info and ldo_info["core"] == k:
            return "power_ldo", "线性稳压供电", dict(core=[k], ldo=ldo_info)
        if kind == "opamp" and len(loops) > 1:
            return (
                "amplifier",
                "多通道模拟反馈",
                dict(core=[k], owners=local, loops=loops, stages=[dict(kind="amplifier", core=k)]),
            )
        if kind == "controller" and local:
            has_crystal = any(g.kind[r] == "crystal" for r in refs)
            if len(g.ports[k]) < 12 and not has_crystal:
                return "core_periphery", "主控、启动与复位", dict(core=[k], owners=local)
        if kind == "dac":
            declared = {
                p["pinNumber"]: p["pinName"].upper() for u in g.cards[k]["units"] for p in u["pins"]
            }
            pins = sorted(g.ports[k], key=number_key)
            sense = [p for p in pins if declared[p.split(".")[1]] == "IREF"]
            coupled = [p for p in pins if declared[p.split(".")[1]].startswith("VCOM")]
            paths = []
            for p in pins:
                n = g.nets[p]
                links = [r for r in g.at(n) & refs if g.kind[r] == "resistor" and not g.by[r] & g.rails]
                if len(links) == 1 and g.roles[p] == "input":
                    paths.append([p, links[0]])
            if len(sense) == 1 and len(coupled) > 1 and paths:
                return (
                    "fanout",
                    "数据输入与多域供电",
                    dict(
                        core=[k],
                        owners=local,
                        paths=paths,
                        stages=[
                            dict(
                                kind="fanout",
                                core=k,
                                inputs=[r[0] for r in paths],
                                coupled=coupled,
                                reference=sense[0],
                            )
                        ],
                    ),
                )
    if len(cores) == 2:
        switches = cores & set(g.of("bjt"))
        if len(switches) == 1 and local:
            device = next(iter(switches))
            load = next(iter(cores - switches))
            base = next(g.nets[p] for p in g.ports[device] if g.roles[p] == "base")
            rs = refs & set(g.of("resistor"))
            supply = [r for r in rs if g.by[r] & g.by[load] - g.rails and g.by[r] & (g.rails - g.gnd)]
            down = [r for r in rs if base in g.by[r] and g.by[r] & g.gnd]
            links = [r for r in rs if base in g.by[r] and not g.by[r] & g.gnd]
            if len(supply) == len(down) == len(links) == 1:
                return (
                    "switched",
                    "外设与开关驱动",
                    dict(
                        core=[load],
                        owners=local,
                        switch=dict(
                            device=device, supplySeries=supply[0], controlSeries=links[0], pullDown=down[0]
                        ),
                    ),
                )
