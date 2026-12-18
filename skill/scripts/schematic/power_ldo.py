"""Generic linear regulator (LDO) discovery and planar horizontal schematic solver."""

import re

from orthogonal import move, tick, up


def _pin_names(card):
    return {
        str(p.get("pinNumber") or p.get("number") or ""): str(p.get("pinName") or p.get("name") or "").upper()
        for u in card.get("units", [{"pins": card.get("pins", [])}])
        for p in u.get("pins", [])
    }


def _is_in_name(upper_name):
    return bool(re.fullmatch(r"(?:A|P)?V?IN\d*|LINE", upper_name))


def _is_out_name(upper_name):
    return bool(re.fullmatch(r"V?OUT\d*|VO\d*", upper_name))


def _is_adj_name(upper_name, net, gnd_nets):
    if net in gnd_nets:
        return False
    return any(tok in upper_name for tok in ("ADJ", "FB", "VFB", "SENSE"))


def _is_en_name(upper_name):
    return upper_name in ("EN", "CE", "SHDN", "SHDN#", "ON", "ON/OFF", "CTRL")


def _is_aux_name(upper_name):
    return upper_name in ("BYP", "BP", "NR", "CBP", "NR/SS", "SS")


def discover_ldo(graph, members=None):
    """Identify an LDO power-stage core and its input/output/adjust/enable passives from graph topology."""
    rails = graph.rails
    gnd = graph.gnd
    refs = set(members) if members is not None else set(graph.kind)
    candidates = [
        k
        for k in sorted(refs)
        if graph.kind.get(k) in ("ldo", "buck")
        and (graph.kind.get(k) == "ldo" or k not in {x[0] for x in getattr(graph, "power", ())})
    ]
    for core in candidates:
        names = _pin_names(graph.cards[core])
        ports = graph.ports[core]
        # Scope compact horizontal LDO solver strictly to <= 6-pin simple linear regulators;
        # feature-rich LDOs/PMICs (e.g. LT3042 SET/ILIM/PGFB, TLV76701 NR/SNS/FB) route via fanout_ic.
        if len(names) > 6:
            continue
        non_rail = graph.by[core] - rails
        if len(non_rail) > 2:
            continue
        in_nets = {
            n
            for pin, n in ports.items()
            if n not in gnd and (_is_in_name(names.get(pin.split(".")[1], "")) or graph.roles.get(pin) == "supply")
        }
        out_nets = {
            n
            for pin, n in ports.items()
            if n not in gnd and n not in in_nets and _is_out_name(names.get(pin.split(".")[1], ""))
        }
        if not in_nets:
            rail_nets = [n for n in (graph.by[core] & (rails - gnd)) if n not in out_nets]
            if rail_nets:
                in_nets = {rail_nets[0]}
        if not out_nets:
            rail_nets = [n for n in (graph.by[core] & (rails - gnd)) if n not in in_nets]
            if rail_nets:
                out_nets = {rail_nets[0]}
        if len(in_nets) != 1 or len(out_nets) != 1:
            continue
        vin_net = next(iter(in_nets))
        vout_net = next(iter(out_nets))
        # Reject switching converters that connect an inductor to non-rail pin.
        non_rail = graph.by[core] - rails
        if any(
            graph.kind.get(r) == "inductor" and (graph.by[r] & non_rail)
            for n in non_rail
            for r in graph.at(n)
            if r in refs
        ):
            continue
        if not (graph.by[core] & gnd) and not any(
            _is_adj_name(names.get(p.split(".")[1], ""), n, gnd) for p, n in ports.items()
        ):
            continue
        g_net = next(iter(graph.by[core] & gnd), next(iter(gnd)))
        in_caps = [r for r in graph.between(vin_net, g_net) if r in refs and graph.kind.get(r) == "capacitor"]
        out_caps = [r for r in graph.between(vout_net, g_net) if r in refs and graph.kind.get(r) == "capacitor"]
        adj_pins = [
            p for p, n in ports.items() if _is_adj_name(names.get(p.split(".")[1], ""), n, gnd)
        ]
        adj_parts = []
        for p in adj_pins:
            an = graph.nets[p]
            adj_parts.extend(r for r in graph.between(vout_net, an) if r in refs and graph.kind.get(r) in ("resistor", "capacitor"))
            adj_parts.extend(r for r in graph.between(an, g_net) if r in refs and graph.kind.get(r) in ("resistor", "capacitor"))
        return dict(
            core=core,
            input=vin_net,
            output=vout_net,
            gnd=g_net,
            inCaps=sorted(in_caps),
            outCaps=sorted(out_caps),
            adjParts=sorted(set(adj_parts)),
        )
    return None


def _names_by_pin(d, role):
    cid = d.roles[role]
    lib_comp = d.lib[d.refs[cid]]
    return {str(q["pinNumber"]): str(q.get("pinName") or "").upper() for q in lib_comp["pins"]}


def draw_power_ldo(d):
    """Place an LDO horizontally left-to-right (VIN+Cin -> LDO -> ADJ/Cout+LED -> VOUT), keeping GND below."""
    c = d.core
    returns = set(d.spec["intent"]["returns"])
    core_rets = sorted(d.networks(c) & returns)
    g = core_rets[0] if core_rets else d.common
    ldo_meta = d.policy.get("ldo") or {}
    names = _names_by_pin(d, c)
    sems = d.semantics_of(c)["pins"]

    vin_net = ldo_meta.get("input")
    vout_net = ldo_meta.get("output")
    if not vin_net:
        vin_cands = [
            d.net(p)
            for p in d.pinmap[c]
            if d.net(p) != g and (_is_in_name(names.get(p.split(".")[1], "")) or sems.get(p.split(".")[1]) == "supply")
        ]
        vin_net = vin_cands[0] if vin_cands else next(iter(d.networks(c) - {g}))
    if not vout_net:
        vout_cands = [
            d.net(p)
            for p in d.pinmap[c]
            if d.net(p) != g and d.net(p) != vin_net and (_is_out_name(names.get(p.split(".")[1], "")) or d.net(p) in d.supplies)
        ]
        vout_net = vout_cands[0] if vout_cands else next(iter(d.networks(c) - {g, vin_net}))

    vin_pins, vout_pins, gnd_pins, adj_pins, en_pins, aux_pins = [], [], [], [], [], []
    for p in d.pinmap[c]:
        n = d.net(p)
        pname = names.get(p.split(".")[1], "")
        if n == g:
            gnd_pins.append(p)
        elif n == vin_net and not _is_en_name(pname):
            vin_pins.append(p)
        elif n == vin_net and _is_en_name(pname):
            vin_pins.append(p)
        elif n == vout_net:
            vout_pins.append(p)
        elif _is_adj_name(pname, n, {g}):
            adj_pins.append(p)
        elif _is_en_name(pname):
            en_pins.append(p)
        elif _is_aux_name(pname):
            aux_pins.append(p)
        else:
            adj_pins.append(p)

    # Orient core: VIN left (180), at least one VOUT right (0), avoid GND pointing up (90).
    def orient_rank(a):
        bad_in = sum(d.mapped(p, a)[2] != 180 for p in vin_pins)
        right_out = sum(d.mapped(p, a)[2] == 0 for p in vout_pins)
        bad_out = len(vout_pins) - right_out
        gnd_up = sum(d.mapped(p, a)[2] == 90 for p in gnd_pins)
        return (bad_in, 0 if right_out else 1, bad_out, gnd_up, int(a != 0), a)

    rot = min(range(0, 360, 90), key=orient_rank)
    d.put(c, 0, 0, rot)
    bx0, by0, bx1, by1 = d.symbol(c, rot)[0]

    # Classify peripherals in this zone cleanly by topology.
    others = [r for r in d.roles if r != c]
    caps = [r for r in others if d.card_kind(r) == "capacitor" and len(d.networks(r)) == 2]
    resistors = [r for r in others if d.card_kind(r) == "resistor" and len(d.networks(r)) == 2]
    diodes = [r for r in others if d.card_kind(r) == "diode" and len(d.networks(r)) == 2]

    used = set()
    adj_top, adj_bot, adj_caps = [], [], []
    if adj_pins:
        adj_net = d.net(adj_pins[0])
        adj_top = [r for r in resistors if d.networks(r) == {vout_net, adj_net}]
        adj_bot = [r for r in resistors if d.networks(r) == {adj_net, g}]
        adj_caps = [r for r in caps if d.networks(r) == {vout_net, adj_net} or d.networks(r) == {adj_net, g}]
        used.update(adj_top + adj_bot + adj_caps)

    aux_caps = []
    for p in aux_pins:
        an = d.net(p)
        matched = [r for r in caps if r not in used and d.networks(r) == {an, g}]
        aux_caps.extend((p, r) for r in matched)
        used.update(matched)

    en_series = []
    for p in en_pins:
        en_n = d.net(p)
        matched = [r for r in resistors if r not in used and en_n in d.networks(r)]
        for r in matched:
            en_series.append((p, r, d.other(r, en_n)))
            used.add(r)

    in_caps = [r for r in caps if r not in used and d.networks(r) == {vin_net, g}]
    used.update(in_caps)
    out_caps = [r for r in caps if r not in used and d.networks(r) == {vout_net, g}]
    used.update(out_caps)

    # Detect output series LED/resistor indicators: vout_net -> r0 -> $mid -> r1 -> g (or single r_load).
    out_series = []
    two_pin_pool = [r for r in (resistors + diodes) if r not in used]
    for r0 in list(two_pin_pool):
        if r0 in used or vout_net not in d.networks(r0):
            continue
        mid = d.other(r0, vout_net)
        if mid == g:
            out_series.append([r0])
            used.add(r0)
            continue
        nexts = [r1 for r1 in two_pin_pool if r1 not in used and r1 != r0 and d.networks(r1) == {mid, g}]
        if len(nexts) == 1:
            out_series.append([r0, nexts[0]])
            used.update((r0, nexts[0]))

    left_vin = [p for p in vin_pins if d.direction(p) == 180]
    left_vout = [p for p in vout_pins if d.direction(p) == 180]
    right_vout = [p for p in vout_pins if d.direction(p) == 0]
    left_gnd = [p for p in gnd_pins if d.direction(p) == 180]
    bot_gnd = [p for p in gnd_pins if d.direction(p) == 270]
    right_gnd = [p for p in gnd_pins if d.direction(p) == 0]
    top_gnd = [p for p in gnd_pins if d.direction(p) == 90]

    cap_half = max([up(d.span(r) / 2) for r in in_caps + out_caps + adj_top + adj_bot], default=15)
    vin_y_pin = min(d.pos(p)[1] for p in left_vin) if left_vin else 0
    vout_y_pin = tick(sum(d.pos(p)[1] for p in (right_vout or vout_pins)) / max(1, len(right_vout or vout_pins)))
    sandwiched_left = bool(left_vout and left_gnd and left_vin)

    y_vin_bus = vin_y_pin
    y_vout_bus = vout_y_pin
    row_top_base = min(y_vin_bus, y_vout_bus, -up(-by0))
    y_gnd_bus = tick(row_top_base - 2 * cap_half - 25)
    has_stacked_col = bool(adj_top and adj_bot) or any(len(b) > 1 for b in out_series)
    if has_stacked_col:
        stack_h = 0
        if adj_top and adj_bot:
            stack_h = max(stack_h, up(d.span(adj_top[0])) + up(d.span(adj_bot[0])) + 45)
        for b in out_series:
            if len(b) > 1:
                stack_h = max(stack_h, sum(up(d.span(x)) for x in b) + 45)
        y_gnd_bus = min(y_gnd_bus, tick(y_vout_bus - stack_h))

    # --- Left side: VIN bus + C_in bank + left VOUT upright flag + direct vertical GND drop ---
    x_left_pins = min([d.pos(p)[0] for p in d.pinmap[c] if d.direction(p) == 180], default=int(bx0))
    x_stair = tick(x_left_pins) - 15
    x_left_vout_flag = x_stair - 20
    in_start_x = (x_left_vout_flag - 25) if left_vout else (x_stair - 30)
    in_last_x = in_start_x
    left_gnd_xs = []
    right_gnd_xs = []
    left_gnd_terms = []
    right_gnd_terms = []

    cap_in_y = tick((y_vin_bus + y_gnd_bus) / 2)
    for idx, r in enumerate(in_caps):
        cx = in_start_x - idx * d.pitch
        d.bias(r, vin_net, cx, cap_in_y, 90)
        d.path(d.terminal(r, vin_net), (cx, y_vin_bus))
        d.path(d.terminal(r, g), (cx, y_gnd_bus))
        in_last_x = cx
        left_gnd_xs.append(cx)
        left_gnd_terms.append(d.terminal(r, g))

    x_vin_flag = in_last_x if in_caps else (in_start_x - 15)
    for p in vin_pins:
        px, py = d.pos(p)
        if py == y_vin_bus and d.direction(p) == 180:
            d.path(p, (x_vin_flag, y_vin_bus))
        elif d.direction(p) == 180:
            d.path(p, (x_stair, py), (x_stair, y_vin_bus), (x_vin_flag, y_vin_bus))
        else:
            t = move((px, py), d.direction(p), 15)
            d.path(p, t, (x_stair, t[1]), (x_stair, y_vin_bus), (x_vin_flag, y_vin_bus))
    if not in_caps:
        d.path((x_stair, y_vin_bus), (x_vin_flag, y_vin_bus), net=vin_net)
    d.require(*vin_pins, *[d.terminal(r, vin_net) for r in in_caps])
    d.flag(vin_net, (x_vin_flag, y_vin_bus), 90, 15)

    # Left VOUT pin (e.g. SOT-223 pin 2) turns UP to an upright power flag when right VOUT exists.
    y_top_clear = up(by1) + 25
    left_vout_wrapped = []
    if left_vout:
        if right_vout:
            for idx_lv, p in enumerate(left_vout):
                px, py = d.pos(p)
                fx = x_left_vout_flag - idx_lv * 15
                d.path(p, (fx, py), net=vout_net)
                d.flag(vout_net, (fx, py), 90, 15)
            d.island(vout_net, "稳压器两侧均有输出引脚，左端输出采用独立朝上电源标志避免跨越绕线。")
        else:
            # No right-side VOUT pins: route left VOUT safely around top to right output bus.
            wrap_x = x_stair - 10
            wrap_y = y_top_clear + (15 if left_gnd and any(d.pos(q)[1] > min(d.pos(v)[1] for v in left_vout) for q in left_gnd) else 0)
            x_out_entry = up(bx1) + 20
            for p in left_vout:
                d.path(p, (wrap_x, d.pos(p)[1]))
            d.path(
                (wrap_x, min(d.pos(p)[1] for p in left_vout)),
                (wrap_x, wrap_y),
                (x_out_entry, wrap_y),
                (x_out_entry, y_vout_bus),
                net=vout_net,
            )
            left_vout_wrapped = list(left_vout)
            left_vout = []

    # GND pins drop straight down cleanly (90° crossing over horizontal VIN/VOUT beats giant top wrap-around).
    x_gnd_drop = x_stair
    for p in left_gnd:
        px, py = d.pos(p)
        d.path(p, (x_gnd_drop, py), (x_gnd_drop, y_gnd_bus))
        left_gnd_xs.append(x_gnd_drop)
        left_gnd_terms.append(p)
    for p in bot_gnd:
        px, _ = d.pos(p)
        d.path(p, (px, y_gnd_bus))
        left_gnd_xs.append(px)
        left_gnd_terms.append(p)
    for p in top_gnd:
        px, py = d.pos(p)
        gx = x_vin_flag - 30
        d.path(p, (px, y_top_clear), (gx, y_top_clear), (gx, y_gnd_bus))
        left_gnd_xs.append(gx)
        left_gnd_terms.append(p)

    # Non-rail EN / AUX pins on core.
    for idx, (p, r, other_n) in enumerate(en_series):
        px, py = d.pos(p)
        side_dir = d.direction(p)
        if side_dir in (0, 180):
            sign = 1 if side_dir == 0 else -1
            ex = px + sign * (40 + idx * d.pitch)
            d.bias(r, d.net(p), ex, py, 180 if sign > 0 else 0)
            d.path(p, d.terminal(r, d.net(p)))
            tail = d.terminal(r, other_n)
            if other_n == g:
                d.path(tail, (d.pos(tail)[0], y_gnd_bus))
                (right_gnd_xs if sign > 0 else left_gnd_xs).append(d.pos(tail)[0])
                (right_gnd_terms if sign > 0 else left_gnd_terms).append(tail)
            elif other_n == vin_net:
                d.path(tail, (d.pos(tail)[0], y_vin_bus))
            else:
                d.port(tail, side_dir, other_n)
    for p in en_pins:
        if not any(item[0] == p for item in en_series):
            d.port(p)

    for idx, (p, r) in enumerate(aux_caps):
        px, py = d.pos(p)
        sign = 1 if d.direction(p) == 0 else -1
        ax = tick(px + sign * 35)
        ay = tick((py + y_gnd_bus) / 2)
        d.bias(r, d.net(p), ax, ay, 90)
        d.path(p, (ax, py), d.terminal(r, d.net(p)))
        d.path(d.terminal(r, g), (ax, y_gnd_bus))
        (right_gnd_xs if sign > 0 else left_gnd_xs).append(ax)
        (right_gnd_terms if sign > 0 else left_gnd_terms).append(d.terminal(r, g))

    # --- Right side: VOUT bus + ADJ divider + C_out bank + optional LED indicator + upright VOUT flag ---
    x_right_pins = max([d.pos(p)[0] for p in d.pinmap[c] if d.direction(p) == 0], default=int(bx1))
    x_out_tap = max(up(bx1), tick(x_right_pins)) + 15
    if right_gnd:
        rx_g = max(d.pos(p)[0] for p in right_gnd) + 15
        for p in right_gnd:
            d.path(p, (rx_g, d.pos(p)[1]), (rx_g, y_gnd_bus))
            right_gnd_terms.append(p)
        right_gnd_xs.append(rx_g)
        x_out_tap = max(x_out_tap, rx_g + 20)

    out_cursor = x_out_tap + 20
    if adj_top and adj_bot:
        y_mid = tick((y_vout_bus + y_gnd_bus) / 2)
        y_top_c = tick((y_vout_bus + y_mid) / 2)
        y_bot_c = tick((y_mid + y_gnd_bus) / 2)
        rt = adj_top[0]
        rb = adj_bot[0]
        adj_net = d.net(adj_pins[0])
        d.bias(rt, vout_net, out_cursor, y_top_c, 90)
        d.bias(rb, adj_net, out_cursor, y_bot_c, 90)
        d.path(d.terminal(rt, vout_net), (out_cursor, y_vout_bus))
        d.path(d.terminal(rt, adj_net), d.terminal(rb, adj_net))
        d.path(d.terminal(rb, g), (out_cursor, y_gnd_bus))
        right_gnd_xs.append(out_cursor)
        right_gnd_terms.append(d.terminal(rb, g))
        for p in adj_pins:
            px, py = d.pos(p)
            pdir = d.direction(p)
            if pdir == 0:
                d.path(p, (x_out_tap + 10, py), (x_out_tap + 10, y_mid), (out_cursor, y_mid))
            elif pdir == 270:
                d.path(p, (px, y_mid), (out_cursor, y_mid))
            else:
                # Escaping underneath the package from left ADJ pin cleanly to divider midpoint.
                step_x = min(x_stair, px - 15)
                y_under = min(y_vin_bus, -up(-by0)) - 15
                d.path(p, (step_x, py), (step_x, y_under), (out_cursor - 15, y_under), (out_cursor - 15, y_mid), (out_cursor, y_mid))
        d.require(*adj_pins, d.terminal(rt, adj_net), d.terminal(rb, adj_net))
        out_cursor += d.pitch

    cap_out_y = tick((y_vout_bus + y_gnd_bus) / 2)
    out_last_x = x_out_tap
    for idx, r in enumerate(out_caps):
        cx = out_cursor + idx * d.pitch
        d.bias(r, vout_net, cx, cap_out_y, 90)
        d.path(d.terminal(r, vout_net), (cx, y_vout_bus))
        d.path(d.terminal(r, g), (cx, y_gnd_bus))
        out_last_x = cx
        right_gnd_xs.append(cx)
        right_gnd_terms.append(d.terminal(r, g))

    if out_caps:
        out_cursor = out_last_x + d.pitch

    for branch in out_series:
        if len(branch) == 1:
            r0 = branch[0]
            d.bias(r0, vout_net, out_cursor, cap_out_y, 90)
            d.path(d.terminal(r0, vout_net), (out_cursor, y_vout_bus))
            d.path(d.terminal(r0, g), (out_cursor, y_gnd_bus))
            right_gnd_terms.append(d.terminal(r0, g))
        else:
            r0, r1 = branch[0], branch[1]
            mid_n = d.other(r0, vout_net)
            h0 = up(d.span(r0) / 2)
            h1 = up(d.span(r1) / 2)
            y0 = tick(y_vout_bus - h0 - 15)
            y1 = tick(y_gnd_bus + h1 + 15)
            d.bias(r0, vout_net, out_cursor, y0, 90)
            d.bias(r1, mid_n, out_cursor, y1, 90)
            d.path(d.terminal(r0, vout_net), (out_cursor, y_vout_bus))
            d.path(d.terminal(r0, mid_n), d.terminal(r1, mid_n))
            d.path(d.terminal(r1, g), (out_cursor, y_gnd_bus))
            d.require(d.terminal(r0, mid_n), d.terminal(r1, mid_n))
            right_gnd_terms.append(d.terminal(r1, g))
        out_last_x = out_cursor
        right_gnd_xs.append(out_cursor)
        out_cursor += d.pitch

    x_out_flag = out_last_x if (out_caps or out_series or adj_top) else (x_out_tap + 15)
    for p in right_vout:
        px, py = d.pos(p)
        if py == y_vout_bus:
            d.path(p, (x_out_flag, y_vout_bus))
        else:
            d.path(p, (x_out_tap, py), (x_out_tap, y_vout_bus), (x_out_flag, y_vout_bus))
    if right_vout or left_vout_wrapped:
        d.path((x_out_tap, y_vout_bus), (x_out_flag, y_vout_bus), net=vout_net)
        d.require(*(right_vout + left_vout_wrapped), *[d.terminal(r, vout_net) for r in out_caps + adj_top])
        d.flag(vout_net, (x_out_flag, y_vout_bus), 90, 15)

    # Local downward GND flags on input and output sides (no long bottom bridge wire across the LDO).
    if left_gnd_xs and right_gnd_xs:
        d.island(g, "稳压器输入侧与输出侧各自就近立朝下接地标志，避免横跨器件底部的长地线。")
    if left_gnd_xs:
        lg0, lg1 = min(left_gnd_xs), max(left_gnd_xs)
        if lg0 != lg1:
            d.path((lg0, y_gnd_bus), (lg1, y_gnd_bus), net=g)
        lg_flag = x_gnd_drop if left_gnd else tick((lg0 + lg1) / 2)
        d.flag(g, (lg_flag, y_gnd_bus), 270, 15)
        if len(left_gnd_terms) > 1:
            d.require(*left_gnd_terms)
    if right_gnd_xs:
        rg0, rg1 = min(right_gnd_xs), max(right_gnd_xs)
        if rg0 != rg1:
            d.path((rg0, y_gnd_bus), (rg1, y_gnd_bus), net=g)
        rg_flag = out_last_x if len(right_gnd_xs) == 1 else tick((rg0 + rg1) / 2)
        d.flag(g, (rg_flag, y_gnd_bus), 270, 15)
        if len(right_gnd_terms) > 1:
            d.require(*right_gnd_terms)
