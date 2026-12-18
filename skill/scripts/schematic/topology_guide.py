"""Structural topology advisor & fallback diagnostics for agent circuit planning.

Helps agents decompose arbitrary unknown schematics onto the small orthogonal set
of domain solvers without chip-specific scripts or trial-and-error fallbacks.
"""


def _fet_roles_complete(graph, ref):
    roles = {graph.roles[p] for p in graph.ports.get(ref, {})}
    return {"drain", "source", "gate"} <= roles


def advise_zone(graph, title, members):
    """Classify one zone by terminal topology and recommend its solver + preflight hints."""
    refs = sorted(set(members))
    active = sorted(r for r in refs if r in graph.cores)
    fets = sorted(r for r in refs if graph.kind.get(r) == "fet")
    drivers = sorted(r for r in refs if graph.kind.get(r) == "driver")
    crystals = sorted(r for r in refs if graph.kind.get(r) == "crystal")
    passives = sorted(r for r in refs if r not in active and r not in crystals)
    unknowns = sorted(r for r in refs if graph.kind.get(r) == "unknown")
    missing_fet = [r for r in fets if not _fet_roles_complete(graph, r)]

    hints = []
    if unknowns:
        hints.append(
            f"器件 {unknowns} 语义识别为 unknown；如引脚仅数字/非标准命名，请在 circuit.json 增加 semantics.<ref>（category/pinRoles）"
        )
    if missing_fet:
        hints.append(
            f"功率管 {missing_fet} 缺少完整 D/S/G 角色；若要匹配 half_bridge，请补充 semantics.<ref>.pinRoles={{D, S, SK, G}}"
        )

    # 1. Discrete FET half-bridge stage.
    if (graph.cascade and set(graph.cascade["core"]) <= set(refs)) or (len(fets) >= 2 and drivers):
        return dict(
            pattern="half_bridge",
            recommendedAlgorithm="half_bridge",
            reason="检测到高/低侧功率管与驱动芯片，应使用 half_bridge 保持图腾柱与 SW 竖向对齐",
            actionHints=hints,
        )

    # 2. Compact <=6-pin linear regulator.
    if any(ldo["core"] in refs for ldo in getattr(graph, "ldos", ())):
        return dict(
            pattern="power_ldo_compact",
            recommendedAlgorithm="power_ldo",
            reason="检测到 <=6 脚紧凑型线性稳压器，适用 power_ldo 左右输入/输出直通与底部共地布局",
            actionHints=hints,
        )

    # 3. Switching converter (Buck/Boost with inductor + feedback).
    if any(k in refs for k, *_ in getattr(graph, "power", ())):
        return dict(
            pattern="switching_buck",
            recommendedAlgorithm="power_train",
            reason="检测到开关引脚与电感/采样链路，适用 power_train 连续电源级布局",
            actionHints=hints,
        )

    # 4. Op-amp feedback chains.
    if any(graph.physical.get(loop["output"]) in refs for loop in getattr(graph, "loops", ())):
        return dict(
            pattern="opamp_feedback",
            recommendedAlgorithm="inverting",
            reason="检测到运放反相/求和闭环反馈，适用 inverting 结构级联",
            actionHints=hints,
        )

    # 5. Single active core zones (complex LDOs like LT3042/TLV76701, MCUs, sensors, connectors).
    if len(active) == 1:
        core = active[0]
        kind = graph.kind.get(core, "unknown")
        deg = len(graph.ports.get(core, {}))
        if any(reg["core"] == core for reg in getattr(graph, "complex_regulators", ())) or (kind == "ldo" and deg > 6):
            return dict(
                pattern="complex_regulator_fanout",
                recommendedAlgorithm="fanout_ic",
                reason="检测到 8+ 脚或含多组辅助网络（如 SET/ILIM/PGFB/NR/SS）的复杂稳压器，应由通用 fanout_ic 按引脚方向分侧展开",
                actionHints=hints,
            )
        if kind == "connector":
            return dict(
                pattern="connector_interface",
                recommendedAlgorithm="fanout_ic",
                reason="检测到排针/连接器接口器件，使用 fanout_ic 整齐引出电源旗标与信号网络标签",
                actionHints=hints,
            )
        if kind in ("transceiver", "usb"):
            return dict(
                pattern="interface_ic_fanout",
                recommendedAlgorithm="fanout_ic",
                reason="检测到总线/串口收发或接口芯片（CAN/RS485/USB-UART 等），适用 fanout_ic 分侧引出差分总线、终端/偏置电阻与去耦电容",
                actionHints=hints,
            )
        if deg >= 12 or crystals or kind == "controller":
            if kind == "controller" and deg < 12 and not crystals:
                return dict(
                    pattern="small_controller",
                    recommendedAlgorithm="core_periphery",
                    reason="检测到小型控制器及其专属偏置外围",
                    actionHints=hints,
                )
            return dict(
                pattern="high_density_or_complex_ic",
                recommendedAlgorithm="fanout_ic",
                reason="检测到高引脚或带外设链的主控/模拟 IC，适用 fanout_ic 分侧母线、去耦阵与串联外设展平",
                actionHints=hints,
            )

    # 6. Pure passive networks (series chains, parallel banks, ladders).
    if not active and passives:
        from series_parallel import decompose_branch_network

        sp = decompose_branch_network(graph.nets, refs, rails=graph.it["rails"])
        if sp:
            return dict(
                pattern="series_parallel_network",
                recommendedAlgorithm="series_chain" if sp["kind"] == "sp_cascade" else sp["kind"],
                reason="检测到纯无源串联/并联/混合梯形网络，适用系列并联专用算法（含连接完整度审计）",
                actionHints=hints,
            )

    if len(active) > 1:
        hints.append(
            f"同一分区包含多颗有源核心 {active}，若并非刻意耦合（如双核或驱动+开关管），建议拆为独立 zones 并在 interfaces 声明共用实名信号"
        )
    return dict(
        pattern="mixed_or_general",
        recommendedAlgorithm="signal",
        reason="通用局部连接拓扑",
        actionHints=hints,
    )


def advise_board(graph, zones):
    """Build full structural advice dict embedded into analysis.json."""
    zone_advice = {}
    all_hints = []
    for z, row in zones.items():
        parts = row["parts"] if isinstance(row, dict) else list(row)
        adv = advise_zone(graph, z, parts)
        zone_advice[z] = adv
        for h in adv["actionHints"]:
            item = f"[{z}] {h}"
            if item not in all_hints:
                all_hints.append(item)
    return dict(zoneAdvice=zone_advice, globalHints=all_hints)


def collect_fallback_warnings(algorithms, zones, graph):
    """Flag non-trivial zones that silently degraded to generic bundle/signal A* routing."""
    warnings = []
    for title, algo in (algorithms or {}).items():
        if algo not in ("bundle", "signal"):
            continue
        members = zones.get(title, [])
        active = [r for r in members if r in graph.cores and len(graph.ports.get(r, {})) > 2]
        if not active and len(members) < 3:
            continue
        adv = advise_zone(graph, title, members)
        warnings.append(
            dict(
                zone=title,
                selected=algo,
                recommended=adv["recommendedAlgorithm"],
                message=f"分区 '{title}' 回退为通用 {algo} 布局（预期推荐 {adv['recommendedAlgorithm']}）；请检查 recognition.json 查看域求解器失败细节并补全 semantics/zones/interfaces",
            )
        )
    return warnings
