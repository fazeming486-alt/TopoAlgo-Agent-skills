"""Select existing drawing algorithms by terminal incidence and declared functional boundaries."""

from collections import defaultdict

from automatic import local_candidates, local_spec, prepared_inputs
from catalogue import number_key
from circuit import Issue, require, strings
from inverting import detect
from layout import branch_families, topology
from transfer import order


def inverting_chain(spec, loops):
    """Trace each summing input upstream through exclusive series links. Reject branched ambiguities."""
    nets = topology(spec)
    by = defaultdict(list)
    for pin, n in nets.items():
        by[pin.rsplit(".", 1)[0]].append(n)
    outputs = {nets[t["output"]]: t for t in loops}
    if len(outputs) != len(loops):
        return
    branches = {v for t in loops for v in t["parallel"]}
    cores = {t["output"].rsplit(".", 1)[0] for t in loops}
    if len(cores) != len(loops):
        return
    free = set(by) - branches - cores
    if any(len(by[k]) != 2 or len(set(by[k])) != 2 for k in free):
        return

    def walk(node, upstream):
        path = []
        while not upstream or node not in outputs:
            items = [k for k in free if node in by[k]]
            if len(items) != 1:
                break
            k = items[0]
            free.remove(k)
            path.append(k)
            node = next(n for n in by[k] if n != node)
            if not node.startswith("$") or node in outputs:
                break
        return node, path

    stages = {}
    links = {}
    for loop in loops:
        core = loop["output"].rsplit(".", 1)[0]
        src, path = walk(nets[loop["sense"]], True)
        if src in links or not path:
            return
        out = nets[loop["output"]]
        links[src] = out
        stages[out] = dict(
            kind="inverting",
            core=core,
            inputs=path[::-1],
            members=[core] + path[::-1] + loop["parallel"],
            branches=[],
        )
    entry = set(links) - set(outputs)
    if len(entry) != 1:
        return
    node = entry.pop()
    group = []
    chain = []
    while node in links:
        node = links.pop(node)
        group.append(stages[node])
        chain.append(outputs[node])
    if len(chain) != len(loops):
        return
    dest, tail = walk(node, False)
    if free or dest.startswith("$"):
        return
    group[-1]["branches"] = tail
    group[-1]["members"].extend(tail)
    return dict(core=[x["core"] for x in group], stages=group, loops=chain)


def anchored_policies(spec, by, ns, members, degrees, graph=None):
    """Topology signatures for measured core-periphery solvers. No device IDs or ref prefixes."""
    rails = spec["intent"]["rails"]
    ground = rails[-1]
    owners = spec["intent"].get("pinOwners", {})
    cores = sorted(
        [k for k in members if degrees[k] > 2 and (graph is None or graph.kind.get(k) not in ("crystal", "diode"))],
        key=lambda k: (-degrees[k], k),
    )
    defs = {d["id"]: d for d in spec["connectivity"]["components"]}
    if not cores:
        return
    core = cores[0]
    legs = [k for k in members if k not in cores]
    if not legs or not all(len(by[k]) == 2 for k in legs):
        return
    supplies = by[core] & set(rails[:-1])
    if len(cores) == 2 and owners and (by[core] & by[cores[1]]) - set(rails):
        pulls = [r for r in legs if r not in owners]
        if pulls and {v.rsplit(".", 1)[0] for v in owners.values()} == set(cores):
            yield "coupled", "双核心总线与独立去耦", dict(core=cores, owners=owners, channels=[pulls])
    if len(cores) != 1:
        return
    if owners:
        yield "core_periphery", "核心与专属外围", dict(core=cores, owners=owners)
    if (
        not supplies
        and ground in by[core]
        and all(len(by[r] & set(rails[:-1])) == 1 and len(by[r] & by[core]) == 1 for r in legs)
    ):
        yield "fan_bank", "重复信号上拉", dict(core=cores, channels=[legs])
    if len(supplies) != 1 or ground not in by[core]:
        return
    high = next(iter(supplies))
    ports = defaultdict(list)
    counts = defaultdict(int)
    for p in defs[core]["pins"]:
        k = core + "." + p["number"]
        if k in ns:
            ports[p["name"].upper()].append(k)
            counts[ns[k]] += 1
    if (
        counts[high] >= 2
        and counts[ground] >= 2
        and all(len((by[r] & by[core]) - {ground, high}) == 1 for r in legs)
    ):
        yield "receptacle", "接口与重复端子", dict(core=cores, mainPath=[high])

    def pick_pin(aliases, role_name):
        pins = [x for a in aliases for x in ports[a]]
        if not pins and graph is not None:
            pins = [
                core + "." + p["number"]
                for p in defs[core]["pins"]
                if (core + "." + p["number"]) in ns
                and graph.roles.get(core + "." + p["number"]) == role_name
            ]
        return pins[0] if len({ns[x] for x in pins}) == 1 else None

    fb = pick_pin(("FB", "VFB"), "feedback")
    sw = pick_pin(("LX", "SW", "PH"), "switch-node")
    if not fb or not sw:
        return
    inductors = [
        r
        for r in legs
        if ns[sw] in by[r]
        and len(by[r] & set(rails[:-1])) == 1
        and (graph is None or graph.kind.get(r) == "inductor")
    ]
    if len(inductors) != 1:
        return
    coil = inductors[0]
    low = next(iter(by[coil] - {ns[sw]}))
    if low == high:
        return

    def between(a, b):
        return [r for r in legs if by[r] == {a, b}]

    upper = between(ns[fb], low)
    lower = between(ns[fb], ground)
    banks = [between(high, ground), between(low, ground)]
    if upper and len(lower) == 1 and all(banks):
        yield (
            "power_train",
            "连续电源与反馈",
            dict(
                core=cores,
                mainPath=[high, core, coil, low],
                parallelGroups=banks,
                feedback=dict(sense=fb, upper=upper, lower=lower),
            ),
        )


def proposals(c, z, row):
    spec = local_spec(c.spec, z)
    roles = spec["intent"]["roles"][z]
    decision = spec["intent"].get("agentLayout", {}).get("zones", {}).get(z, {})
    if decision.get("draw"):
        yield "agent_" + decision["draw"], "Agent 指定构图", dict(core=[decision["core"]] if "core" in decision else [])
        return
    if "policy" in row:
        require(
            isinstance(row["policy"], dict) and not "flow" in row,
            "POLICY",
            z,
            "策略格式错误或与 flow 冲突",
            "选择 flow 或 policy 其中一项",
        )
        yield "explicit", "显式电路意图", row["policy"]
        return
    require(
        all(k == v for k, v in roles.items()),
        "ROLE",
        z,
        "自定义角色缺少策略",
        "省略 roles 或同时填写 policy",
    )
    by = defaultdict(set)
    nodes = defaultdict(set)
    ns = topology(spec)
    for pin, n in ns.items():
        r = pin.rsplit(".", 1)[0]
        by[r].add(n)
        if n not in spec["intent"]["rails"]:
            nodes[n].add(r)
    degrees = {p["id"]: len(p["pins"]) for p in spec["connectivity"]["components"]}
    members = sorted(roles, key=number_key)
    rails = spec["intent"]["rails"]
    if "flow" in row:
        layers = row["flow"]
        require(
            isinstance(layers, list) and layers,
            "FLOW",
            z,
            "缺少阅读顺序",
            "按从输入到输出列出各级位号，同级用数组",
        )
        layers = [strings([v] if isinstance(v, str) else v, z + ".flow") for v in layers]
        require(
            all(layers) and sorted(sum(layers, [])) == sorted(members),
            "FLOW",
            z,
            "级次未覆盖全部符号",
            "每个符号恰好使用一次，分部件使用 U1__1 等求解 ID",
        )
    else:
        layers = None
    loops = detect(spec)
    style = row.get("style", "auto") if isinstance(row, dict) else "auto"
    if style == "fanout" and not layers:
        cores_sorted = sorted(
            [k for k in members if degrees[k] > 2 and c.graph.kind.get(k) not in ("crystal", "diode")],
            key=lambda k: (-degrees[k], k),
        )
        if cores_sorted:
            yield "fanout_ic", "显式指定核心引脚扇出", dict(core=[cores_sorted[0]], fanout="yes", owners=spec["intent"].get("pinOwners", {}))
            return

    from power_bridge import discover_h_bridge, discover_half_bridge

    hbridge = None if layers else discover_h_bridge(c.graph, members)
    if hbridge and style != "fanout":
        yield "h_bridge", "四管对称H桥功率级", dict(core=hbridge["core"], hbridge=hbridge)

    from analog_chain import discover_analog_chain

    achain = None if layers else discover_analog_chain(c.graph, spec, members)
    if achain and style != "fanout":
        yield "analog_chain", "模拟前端与运放信号链", dict(core=achain["core"], analogChain=achain)
        return

    from channel_array import discover_channel_array

    ch_arr = None if layers else discover_channel_array(c.graph, spec, members)
    if ch_arr and style != "fanout":
        yield "channel_array", "多路同构通道阵列", dict(core=ch_arr["core"], channelArray=ch_arr)

    hb = None if layers else discover_half_bridge(c.graph, members)
    if hb and style != "fanout":
        yield "half_bridge", "半桥功率驱动与开关级", dict(core=hb["core"], bridge=hb)

    from power_ldo import discover_ldo

    ldo_info = None if layers else discover_ldo(c.graph, members)
    if ldo_info and style != "fanout":
        yield "power_ldo", "线性稳压供电", dict(core=[ldo_info["core"]], ldo=ldo_info)

    from discovery import policies

    auto_policy = policies(c.graph, spec, members, loops)
    if auto_policy and not layers:
        yield auto_policy
        if auto_policy[0] != "core_periphery":
            return
    if loops:
        from inverting import compose_chain

        auto = compose_chain(spec, loops, c.graph.hints.get("inputs", [])) or inverting_chain(spec, loops)
        if auto:
            require(
                not layers,
                "FLOW",
                z,
                "自动判定了反馈链，不能再强制通用排列",
                "去掉 flow，或在 policy 中显式声明 stage 和 loop",
            )
            yield "inverting", "级联反相反馈", auto
            if any(s.get("legs") for s in auto["stages"]):
                from copy import deepcopy

                alternate = deepcopy(auto)
                for stage in alternate["stages"]:
                    if stage.get("legs"):
                        stage["legs"].reverse()
                        if stage.get("start") and not c.graph.hints.get("inputs"):
                            stage["inputs"], stage["legs"][0] = stage["legs"][0], stage["inputs"]
                if alternate != auto:
                    yield "inverting", "并列输入与返回支路", alternate
            return
        raise Issue(
            "FEEDBACK",
            z,
            "发现反馈但无法唯一确定输入链与输出支路",
            "核对串联支路，复杂闭环用 policy.stages 和 loops 声明，见 intent.md",
        )
    if not layers and all(len(by[r]) == degrees[r] == 2 for r in members):
        full = [g for g in branch_families(spec, z) if set(sum(g["branches"], [])) == set(members)]
        if len(full) == 1:
            shapes = {c.cards[k]["kind"] for k in members}
            title = (
                "共用母线与独立中点"
                if any(len(v) > 1 for v in full[0]["branches"])
                else ("并联电容" if shapes == {"C"} else "共用母线")
            )
            yield "parallel_bank", title, dict(core=[])
            return
        from series_parallel import decompose_branch_network

        sp = decompose_branch_network(ns, members, rails)
        if sp:
            if sp["kind"] == "series":
                yield "series_chain", "串联支路", dict(core=[], series_parallel=sp)
                return
            title = "串并联阶梯网络" if sp["kind"] == "sp_cascade" else "串并联支路"
            yield "series_chain" if sp["kind"] == "sp_cascade" else "parallel_bank", title, dict(core=[], series_parallel=sp)
            return
        common = set.intersection(*(by[r] for r in members))
        if (
            len(common) == 1
            and common <= set(rails)
            and len(set.union(*(by[r] for r in members))) == len(members) + 1
        ):
            yield "pulls", "共享端点支路", dict(core=[], stages=[dict(kind="pulls", members=members)])
            return
    enclosed = [r for r in members if any(u.get("enclosure") for u in c.cards[r.split("__")[0]]["units"])]
    if not layers and len(enclosed) == 1:
        k = enclosed[0]
        supply = (set(rails) - set(spec["intent"]["returns"])) & by[k]
        low = by[k] & set(spec["intent"]["returns"])
        if len(supply) == len(low) == 1:
            yield (
                "tapped",
                "双联调节与外围",
                dict(
                    core=[k],
                    stages=[
                        dict(
                            kind="tapped",
                            core=k,
                            members=members,
                            supply=next(iter(supply)),
                            returnNet=next(iter(low)),
                        )
                    ],
                ),
            )
    if not layers:
        yield from anchored_policies(spec, by, ns, members, degrees, graph=c.graph)
        cores_sorted = sorted(
            [k for k in members if degrees[k] > 2 and c.graph.kind.get(k) not in ("crystal", "diode")],
            key=lambda k: (-degrees[k], k),
        )
        if len(cores_sorted) == 1 and (
            degrees[cores_sorted[0]] >= 12
            or "__" in cores_sorted[0]
            or c.graph.kind.get(cores_sorted[0]) in (
                "connector", "ldo", "transceiver", "usb", "buck",
                "sensor", "adc", "dac", "converter", "driver", "controller", "mcu", "fpga", "rf",
            )
            or c.graph.styles.get(cores_sorted[0]) == "fanout"
        ):
            ckind = c.graph.kind.get(cores_sorted[0])
            ftitle = {
                "connector": "外部接口",
                "ldo": "精密稳压",
                "buck": "电源变换",
                "transceiver": "总线收发",
                "usb": "USB接口",
                "opamp": "模拟调理",
                "dac": "数模转换",
                "adc": "模数转换",
                "sensor": "传感采集",
                "converter": "数据转换",
                "driver": "驱动接口",
                "controller": "主控系统",
            }.get(ckind, "芯片外围")
            yield "fanout_ic", ftitle, dict(core=[cores_sorted[0]], fanout="yes", owners=spec["intent"].get("pinOwners", {}))
        layers = order(members, nodes, degrees)
    for kind in ("signal", "bundle"):
        policy = dict(core=[layers[0][0]], stages=[dict(kind=kind, members=g) for g in layers])
        if kind == "signal":
            policy["direction"] = "forward"
        if spec["intent"].get("pinOwners"):
            policy["owners"] = spec["intent"]["pinOwners"]
        yield kind, "多级信号路径" if kind == "signal" else "按引脚展开", policy


def recognize(c):
    zones = {}
    trace = []
    c.search = {}
    for z, (title, row) in zip(c.spec["intent"]["roles"], c.zones.items(), strict=True):
        record = dict(zone=z, title=title, parts=row["parts"], attempts=[])
        trace.append(record)
        fits = []
        for kind, label, policy in proposals(c, z, row):
            policy = dict(policy, title=(label if row.get("auto") else title))
            rec = dict(method=kind, reason=label)
            record["attempts"].append(rec)
            attempts = []
            try:
                if kind == "explicit":
                    from structures import validate

                    isolated = local_spec(c.spec, z)
                    isolated["intent"]["roles"] = {z: c.spec["intent"]["roles"][z]}
                    validate(isolated, dict(zones={z: policy}))
                choices = local_candidates(c.spec, c.geometry, c.sizes, c.shapes, z, policy, attempts)
            except (
                KeyError,
                ValueError,
                IndexError,
                TypeError,
                StopIteration,
                AssertionError,
                AttributeError,
            ) as exc:
                rec["problems"] = [str(exc)]
                continue
            if choices:
                rec["score"] = choices[0]["score"]
                fits.append((choices[0]["score"], kind, policy, choices, attempts))
                if kind in {"tapped", "coupled", "fan_bank", "receptacle", "power_train", "core_periphery", "h_bridge", "channel_array", "half_bridge", "power_ldo", "series_chain", "fanout_ic"}:
                    break
            else:
                rec["problems"] = [a.get("errors") for a in attempts if a.get("errors")][:2]
        if not fits:
            e = Issue(
                "LOCAL_LAYOUT",
                title,
                "未找到可通过检查的局部布局",
                "查看 attempts 中的具体引脚。检查供电归属，或按功能补充 flow / policy。不要移动电气端点",
            )
            e.detail["attempts"] = record["attempts"]
            raise e
        _, record["selected"], zones[z], choices, attempts = min(fits, key=lambda q: q[0])
        pool = {}
        for _, kind, policy, options, history in fits:
            from automatic import signature

            for opt in options:
                key = signature([opt["plan"]["parts"], opt["plan"]["wires"]])
                pool.setdefault(key, dict(opt, method=kind, policy=policy))
        c.search[z] = (
            sorted(pool.values(), key=lambda x: x["score"])[:12],
            [d for *_, hist in fits for d in hist],
        )
    intent = dict(zones=zones)
    if c.graph.cascade:
        intent["railDomains"] = c.graph.cascade["railDomains"]
    return intent, trace, prepared_inputs(c.spec, intent, c.geometry, c.sizes, c.shapes)
