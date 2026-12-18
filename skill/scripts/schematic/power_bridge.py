"""Role-driven half-bridge + GaN/MOSFET power stage solver (works across arbitrary pin names)."""

from collections import defaultdict
from itertools import combinations

from circuit import is_return_rail
from layout import rotate
from orthogonal import connect_tree, move, tick, up


def _role_pins(d, r, role_name):
    sem = d.semantics_of(r)
    by_role = sem.get("pinRoles", {}).get(role_name, [])
    if by_role:
        return [r + "." + q for q in by_role if (r + "." + q) in d.pinmap[r]]
    pins_sem = sem.get("pins", {})
    return [p for p in d.pinmap[r] if pins_sem.get(p.rsplit(".", 1)[1]) == role_name]


def _single_net(d, pins):
    ns = {d.net(p) for p in pins}
    return next(iter(ns)) if len(ns) == 1 else None


def discover_half_bridge(graph, members):
    """Detect a driver + high/low FET/GaN half-bridge topology using normalized pin semantics."""
    refs = set(members)
    drivers = [r for r in refs if graph.kind.get(r) == "driver"]
    fets = [r for r in refs if graph.kind.get(r) == "fet"]
    if len(drivers) != 1 or len(fets) != 2:
        return None
    driver = drivers[0]

    def role_net(r, role_name):
        sem = graph.semantics[r]
        pins = sem.get("pinRoles", {}).get(role_name, [])
        if not pins:
            pins = [q for q, rl in sem.get("pins", {}).items() if rl == role_name]
        ns = {graph.nets[r + "." + q] for q in pins if (r + "." + q) in graph.nets}
        return next(iter(ns)) if len(ns) == 1 else None

    ho = role_net(driver, "high-drive")
    lo = role_net(driver, "low-drive")
    if not ho or not lo or ho == lo:
        return None

    q_a, q_b = fets
    for high, low in ((q_a, q_b), (q_b, q_a)):
        sw_hi = role_net(high, "source")
        sw_lo = role_net(low, "drain")
        bus_hi = role_net(high, "drain")
        ret_lo = role_net(low, "source")
        if not (sw_hi and sw_lo and sw_hi == sw_lo and bus_hi and ret_lo and bus_hi != ret_lo):
            continue
        drv_sw = role_net(driver, "switch-node")
        if drv_sw and drv_sw != sw_hi:
            continue
        return dict(
            core=[driver, high, low],
            driver=driver,
            high=high,
            low=low,
            sw=sw_hi,
            hiBus=bus_hi,
            loRet=ret_lo,
        )
    return None


def _orient_fet(d, r):
    """Orient a FET/GaN so drain points UP (90), source DOWN (270), gate LEFT (180)."""
    drain = _role_pins(d, r, "drain")
    source = _role_pins(d, r, "source")
    gate = _role_pins(d, r, "gate")

    def score_pose(angle, mirror):
        loss = 0
        for pins, wanted in ((drain, 90), (source, 270), (gate, 180)):
            for p in pins:
                _, _, rot = d.mapped(p, 0)
                eff = ((180 - rot if mirror else rot) + angle) % 360
                if eff != wanted:
                    loss += 1
        return (loss, int(mirror), int(angle != 0), angle)

    best = min(
        ((score_pose(a, m), a, m) for m in (False, True) for a in (0, 90, 180, 270)),
        key=lambda x: x[0],
    )
    return best[1], best[2]


def _series_between(d, start_net, end_net, candidates):
    """Find a direct or short passive chain from start_net to end_net among candidate parts."""
    if start_net == end_net:
        return []
    direct = [r for r in candidates if d.networks(r) == {start_net, end_net}]
    if direct:
        return direct
    for r in candidates:
        if start_net not in d.networks(r):
            continue
        mid = d.other(r, start_net)
        if mid in d.spec["intent"]["rails"]:
            continue
        nxt = [k for k in candidates if k != r and d.networks(k) == {mid, end_net}]
        if nxt:
            return [r, nxt[0]]
    return []


def draw_half_bridge(d):
    """Place driver, bootstrap, gate drives, GaN/FET leg, bus caps and output stage cleanly."""
    meta = d.policy["bridge"]
    drv = meta["driver"]
    qh = meta["high"]
    ql = meta["low"]
    sw_net = meta["sw"]
    hi_bus = meta["hiBus"]
    lo_ret = meta["loRet"]
    rails = set(d.spec["intent"]["rails"])
    returns = set(d.spec["intent"].get("returns", ())) | {n for n in rails if is_return_rail(n)}
    cross_ports = d.spec["intent"].get("cross_ports") or {}

    ho_pins = _role_pins(d, drv, "high-drive")
    lo_pins = _role_pins(d, drv, "low-drive")
    sw_pins = _role_pins(d, drv, "switch-node")
    vbst_pins = _role_pins(d, drv, "bootstrap")
    right_wanted = [(p, 0) for p in ho_pins + lo_pins + sw_pins + vbst_pins]
    drv_angle = d.orient_core(drv, right_wanted)
    d.put(drv, 0, 0, drv_angle)

    drv_box = d.parts[d.roles[drv]]["bbox"]
    qh_ang, qh_mir = _orient_fet(d, qh)
    ql_ang, ql_mir = _orient_fet(d, ql)
    qh_box_0, _ = d.symbol(qh, qh_ang)
    ql_box_0, _ = d.symbol(ql, ql_ang)

    # Identify passives by their connections.
    passives = sorted(r for r in d.roles if r not in (drv, qh, ql) and len(d.pinmap[r]) == 2)
    used = set()

    ho_net = _single_net(d, ho_pins)
    lo_net = _single_net(d, lo_pins)
    qh_gate = _single_net(d, _role_pins(d, qh, "gate"))
    ql_gate = _single_net(d, _role_pins(d, ql, "gate"))

    ho_drive = _series_between(d, ho_net, qh_gate, passives)
    lo_drive = _series_between(d, lo_net, ql_gate, [r for r in passives if r not in ho_drive])
    used.update(ho_drive + lo_drive)

    vbst_net = _single_net(d, vbst_pins) if vbst_pins else None
    drv_vcc_pins = [p for p in _role_pins(d, drv, "supply") if d.net(p) in rails]
    vcc_net = d.net(drv_vcc_pins[0]) if drv_vcc_pins else None
    drv_ret_pins = [p for p in _role_pins(d, drv, "return") if d.net(p) in returns]

    shunt_res = []
    pwr_ret = lo_ret
    if lo_ret not in returns:
        shunt_res = [
            r
            for r in passives
            if r not in used
            and d.card_kind(r) == "resistor"
            and lo_ret in d.networks(r)
            and d.other(r, lo_ret) in returns
        ]
        if shunt_res:
            pwr_ret = d.other(shunt_res[0], lo_ret)
            used.update(shunt_res)
    drv_ret = d.net(drv_ret_pins[0]) if drv_ret_pins else pwr_ret

    boot_cap = []
    boot_diode = []
    if vbst_net:
        boot_cap = [
            r for r in passives if r not in used and d.networks(r) == {vbst_net, sw_net}
        ]
        used.update(boot_cap)
        if vcc_net:
            boot_diode = [
                r for r in passives if r not in used and d.networks(r) == {vcc_net, vbst_net}
            ]
            used.update(boot_diode)

    gate_pulldowns_hi = [
        r for r in passives if r not in used and d.networks(r) == {qh_gate, sw_net}
    ]
    gate_pulldowns_lo = [
        r for r in passives if r not in used and d.networks(r) == {ql_gate, lo_ret}
    ]
    used.update(gate_pulldowns_hi + gate_pulldowns_lo)

    out_inductor = [
        r
        for r in passives
        if r not in used
        and d.card_kind(r) == "inductor"
        and sw_net in d.networks(r)
        and d.other(r, sw_net) not in rails
    ]
    used.update(out_inductor)
    vout_net = d.other(out_inductor[0], sw_net) if out_inductor else None

    bus_caps = [r for r in passives if r not in used and d.networks(r) == {hi_bus, pwr_ret}]
    vcc_caps = [
        r for r in passives if r not in used and vcc_net and d.networks(r) == {vcc_net, drv_ret}
    ]
    vout_caps = [
        r for r in passives if r not in used and vout_net and d.networks(r) == {vout_net, pwr_ret}
    ]
    used.update(bus_caps + vcc_caps + vout_caps)
    remaining = [r for r in passives if r not in used]

    # Compute clean grid coordinates for Q_H (upper right) and Q_L (lower right).
    has_pulldowns = bool(gate_pulldowns_hi or gate_pulldowns_lo)
    if has_pulldowns:
        corridor = max(165, 85 + 65 * max(len(ho_drive), len(lo_drive), 1))
        if boot_cap:
            corridor = max(corridor, 200)
    else:
        corridor = max(130, 75 + 55 * max(len(ho_drive), len(lo_drive), 1))
        if boot_cap:
            corridor = max(corridor, 145)
    fet_x = up(drv_box[2]) + corridor + up(-qh_box_0[0])
    sw_mid_y = 0
    sw_gap = 55 if has_pulldowns else 30
    qh_y = tick(sw_mid_y + sw_gap + up(-qh_box_0[1]))
    ql_y = tick(sw_mid_y - sw_gap - up(ql_box_0[3]))

    d.put(qh, fet_x, qh_y, qh_ang, qh_mir)
    d.put(ql, fet_x, ql_y, ql_ang, ql_mir)

    qh_d = _role_pins(d, qh, "drain")
    qh_s = _role_pins(d, qh, "source")
    ql_d = _role_pins(d, ql, "drain")
    ql_s = _role_pins(d, ql, "source")
    qh_sk = _role_pins(d, qh, "sense-return")
    ql_sk = _role_pins(d, ql, "sense-return")

    # Power rails for half-bridge leg: VBUS top, SW middle, GND bottom.
    hi_rail_y = max(d.pos(p)[1] for p in qh_d) + (20 if has_pulldowns else 15)
    lo_rail_y = min(d.pos(p)[1] for p in ql_s) - (20 if has_pulldowns else 15)
    d.shared_rail(qh_d, "x", hi_rail_y, net=hi_bus)
    d.flag(hi_bus, (min(d.pos(p)[0] for p in qh_d), hi_rail_y), 90, 10)

    lo_left_x = min(d.pos(p)[0] for p in ql_s)
    if gate_pulldowns_lo:
        qg_lo_x = d.pos(_role_pins(d, ql, "gate")[0])[0]
        lo_left_x = min(lo_left_x, qg_lo_x - 35 - (len(gate_pulldowns_lo) - 1) * 30)
    if ql_sk:
        lo_left_x = min(lo_left_x, min(d.pos(p)[0] for p in ql_sk) - 15)
    d.shared_rail(ql_s, "x", lo_rail_y, net=lo_ret)
    lo_right_x = max(d.pos(p)[0] for p in ql_s)
    if lo_left_x < min(d.pos(p)[0] for p in ql_s):
        d.path((lo_left_x, lo_rail_y), (min(d.pos(p)[0] for p in ql_s), lo_rail_y), net=lo_ret)
    if shunt_res:
        r_sh = shunt_res[0]
        shunt_x = tick(min(d.pos(p)[0] for p in ql_s))
        shunt_y = tick(lo_rail_y - 30)
        d.put(r_sh, shunt_x, shunt_y, d.orient(r_sh, lo_ret, 90))
        d.path((shunt_x, lo_rail_y), d.terminal(r_sh, lo_ret), net=lo_ret)
        d.require(d.terminal(r_sh, lo_ret), *ql_s)
        d.flag(pwr_ret, d.terminal(r_sh, pwr_ret), 270, 10)
        sense_stub = 25 if lo_ret in cross_ports else 35
        d.port((max(lo_right_x, shunt_x), lo_rail_y), 0, lo_ret, sense_stub)
    else:
        d.flag(lo_ret, (lo_left_x, lo_rail_y), 270, 10)

    # SW spine joins Q_H source pins, sense-return, Q_L drain pins across full X span.
    drv_gate_ys = {d.pos(p)[1] for p in ho_pins + lo_pins}
    sw_hi_y = min(d.pos(p)[1] for p in qh_s) - 15
    while sw_hi_y in drv_gate_ys and sw_hi_y > sw_mid_y:
        sw_hi_y -= 5
    sw_lo_y = max(d.pos(p)[1] for p in ql_d) + 15
    while sw_lo_y in drv_gate_ys and sw_lo_y < sw_mid_y:
        sw_lo_y += 5
    sw_left_x = min(d.pos(p)[0] for p in qh_s + ql_d)
    if gate_pulldowns_hi:
        qg_hi_x = d.pos(_role_pins(d, qh, "gate")[0])[0]
        sw_left_x = min(sw_left_x, qg_hi_x - 35 - (len(gate_pulldowns_hi) - 1) * 30)
    if qh_sk:
        sw_left_x = min(sw_left_x, min(d.pos(p)[0] for p in qh_sk) - 15)
    sw_spine_x = max(d.pos(p)[0] for p in qh_s + ql_d)
    d.shared_rail(qh_s, "x", sw_hi_y, net=sw_net)
    d.path((sw_left_x, sw_hi_y), (sw_spine_x, sw_hi_y), net=sw_net)
    d.shared_rail(ql_d, "x", sw_lo_y, net=sw_net)
    d.path((sw_left_x, sw_lo_y), (sw_spine_x, sw_lo_y), net=sw_net)
    d.path((sw_spine_x, sw_hi_y), (sw_spine_x, sw_lo_y), net=sw_net)
    d.require(*(qh_s + ql_d))

    # Connect Kelvin sense pins cleanly without colliding with gate resistors.
    for sk_pins, target_net, y_ref, base_pins in (
        (qh_sk, sw_net, sw_hi_y, qh_s),
        (ql_sk, lo_ret, lo_rail_y, ql_s),
    ):
        for p in sk_pins:
            if d.net(p) == target_net:
                px, py = d.pos(p)
                tx = px - 15
                d.path(p, (tx, py), (tx, y_ref), (min(d.pos(q)[0] for q in base_pins), y_ref))
                d.require(p, *base_pins)

    wired_gate_nets = set()

    # Route gate drives neatly in horizontal tracks from driver HO/LO to FET gates.
    def place_gate_chain(drv_pin, fet_gate_pin, parts_list, drv_net):
        wired_gate_nets.add(drv_net)
        gx, gy = d.pos(fet_gate_pin)
        dx, dy = d.pos(drv_pin)
        if not parts_list:
            d.path(drv_pin, (dx + 25, dy), (dx + 25, gy), fet_gate_pin, net=drv_net)
            d.require(drv_pin, fet_gate_pin)
            return
        cur_net = drv_net
        prev_pt = drv_pin
        n_parts = len(parts_list)
        start_x = up(drv_box[2]) + (100 if has_pulldowns else 90)
        step = max(50 if has_pulldowns else 45, int((gx - start_x - (45 if has_pulldowns else 35)) // max(1, n_parts)))
        for idx, r in enumerate(parts_list):
            px = tick(start_x + idx * step)
            d.put(r, px, gy, d.orient(r, cur_net, 180))
            left_t = d.terminal(r, cur_net)
            if idx == 0:
                bend_x = up(drv_box[2]) + (70 if has_pulldowns else 65)
                d.path(prev_pt, (bend_x, dy), (bend_x, gy), left_t, net=cur_net)
                d.require(prev_pt, left_t)
            else:
                d.path(prev_pt, left_t, net=cur_net)
                d.require(prev_pt, left_t)
            cur_net = d.other(r, cur_net)
            wired_gate_nets.add(cur_net)
            prev_pt = d.terminal(r, cur_net)
        wired_gate_nets.add(cur_net)
        d.path(prev_pt, fet_gate_pin, net=cur_net)
        d.require(prev_pt, fet_gate_pin)

    if ho_pins:
        qg_hi = _role_pins(d, qh, "gate")[0]
        place_gate_chain(ho_pins[0], qg_hi, ho_drive, ho_net)
        for idx, r in enumerate(gate_pulldowns_hi):
            px = d.pos(qg_hi)[0] - 35 - idx * 30
            gy = d.pos(qg_hi)[1]
            d.put(r, px, tick((gy + sw_hi_y) / 2), d.orient(r, qh_gate, 90))
            d.path(d.terminal(r, qh_gate), (px, gy), net=qh_gate)
            d.path(d.terminal(r, sw_net), (px, sw_hi_y), net=sw_net)
            d.require(qg_hi, d.terminal(r, qh_gate))
            d.require(d.terminal(r, sw_net), *qh_s)

    if lo_pins:
        qg_lo = _role_pins(d, ql, "gate")[0]
        place_gate_chain(lo_pins[0], qg_lo, lo_drive, lo_net)
        for idx, r in enumerate(gate_pulldowns_lo):
            px = d.pos(qg_lo)[0] - 35 - idx * 30
            gy = d.pos(qg_lo)[1]
            d.put(r, px, tick((gy + lo_rail_y) / 2), d.orient(r, ql_gate, 90))
            d.path(d.terminal(r, ql_gate), (px, gy), net=ql_gate)
            d.path(d.terminal(r, lo_ret), (px, lo_rail_y), net=lo_ret)
            d.require(qg_lo, d.terminal(r, ql_gate))
            d.require(d.terminal(r, lo_ret), *ql_s)

    # Connect driver SW pin to SW bottom rail cleanly (inside corridor left of gate tracks).
    sw_track_x = up(drv_box[2]) + 50
    if sw_pins:
        sx, sy = d.pos(sw_pins[0])
        d.path(sw_pins[0], (sw_track_x, sy), (sw_track_x, sw_lo_y), (sw_left_x, sw_lo_y), net=sw_net)
        d.require(sw_pins[0], *qh_s, *ql_d)

    # Bus & driver supply setup before diode routing so 12V joins cleanly when both exist.
    v_top = up(drv_box[3]) + (75 if has_pulldowns else 60)
    v_bot = up(drv_box[3]) + (25 if has_pulldowns else 15)
    left_x = -up(-drv_box[0]) - 35
    # Place bootstrap cap & diode cleanly left of gate tracks without crossing own pins.
    if vbst_pins and boot_cap:
        vb_pin = vbst_pins[0]
        vx, vy = d.pos(vb_pin)
        vbst_track_x = up(drv_box[2]) + 15
        cap_x = up(drv_box[2]) + 35
        cap_y = tick(vy + 45)
        c_boot = boot_cap[0]
        d.put(c_boot, cap_x, cap_y, d.orient(c_boot, vbst_net, 90))
        c_top = d.terminal(c_boot, vbst_net)
        c_bot = d.terminal(c_boot, sw_net)
        c_top_x, c_top_y = d.pos(c_top)
        c_top_stub = c_top_y + 15
        d.path(vb_pin, (vbst_track_x, vy), (vbst_track_x, c_top_stub), (c_top_x, c_top_stub), c_top, net=vbst_net)
        if sw_pins:
            d.path(c_bot, (cap_x, sw_lo_y), net=sw_net)
            d.path((cap_x, sw_lo_y), (sw_track_x, sw_lo_y), net=sw_net)
        else:
            d.path(c_bot, (cap_x, sw_lo_y), (sw_left_x, sw_lo_y), net=sw_net)
        d.require(vb_pin, c_top)
        d.require(c_bot, *qh_s, *ql_d)
        if boot_diode:
            d_boot = boot_diode[0]
            dx_pos = tick(drv_box[0] + 15)
            dy_pos = tick(v_top)
            d.put(d_boot, dx_pos, dy_pos, d.orient(d_boot, vcc_net, 180))
            d.path(d.terminal(d_boot, vbst_net), (vbst_track_x, dy_pos), (vbst_track_x, c_top_stub), net=vbst_net)
            d.require(d.terminal(d_boot, vbst_net), c_top)
            if not vcc_caps:
                d.flag(vcc_net, d.terminal(d_boot, vcc_net), 180, 15)

    # Bus decoupling capacitor bank above sw_mid_y (local GND flag avoids crossing SW wire at y=0).
    right_cursor = max(
        up(d.parts[d.roles[qh]]["bbox"][2]),
        up(d.parts[d.roles[ql]]["bbox"][2]),
        up(sw_spine_x),
    ) + 55
    if bus_caps:
        bank_x = right_cursor
        bus_bot_y = sw_mid_y + (40 if has_pulldowns else 20)
        end_x = d.parallel_bank(
            bus_caps,
            hi_bus,
            pwr_ret,
            bank_x,
            tick((hi_rail_y + bus_bot_y) / 2),
            max(d.pitch, 55),
            hi_rail_y,
            bus_bot_y,
        )
        hi_join_x = max(d.pos(p)[0] for p in qh_d)
        d.path((hi_join_x, hi_rail_y), (end_x, hi_rail_y), net=hi_bus)
        d.flag(pwr_ret, (end_x, bus_bot_y), 270, 10)
        d.require(*qh_d, *[d.terminal(r, hi_bus) for r in bus_caps])
        d.require(*[d.terminal(r, pwr_ret) for r in bus_caps])
        right_cursor = end_x + 45

    # Output inductor and output capacitor bank (if present).
    if out_inductor:
        l_out = out_inductor[0]
        lx = right_cursor + 25
        d.put(l_out, lx, sw_mid_y, d.orient(l_out, sw_net, 180))
        d.path((sw_spine_x, sw_mid_y), d.terminal(l_out, sw_net), net=sw_net)
        d.require(d.terminal(l_out, sw_net), *qh_s)
        out_pin = d.terminal(l_out, vout_net)
        if vout_caps:
            vx = up(d.parts[d.roles[l_out]]["bbox"][2]) + 45
            vout_bot_y = sw_mid_y - 80
            v_end = d.parallel_bank(
                vout_caps,
                vout_net,
                pwr_ret,
                vx,
                tick((sw_mid_y + vout_bot_y) / 2),
                max(d.pitch, 55),
                sw_mid_y,
                vout_bot_y,
            )
            d.path(out_pin, (v_end, sw_mid_y), net=vout_net)
            d.flag(pwr_ret, (v_end, vout_bot_y), 270, 10)
            d.flag(vout_net, (v_end, sw_mid_y), 0, 15)
        else:
            d.port(out_pin, 0, vout_net, 35)
    elif not vout_caps:
        sw_stub = 25 if sw_net in cross_ports else 35
        d.port((sw_spine_x, sw_mid_y), 0, sw_net, sw_stub)

    # Local return islands for driver / bus / output decoupling are standard in power stages.
    d.island(pwr_ret, "功率级强弱地回路就近立 flag，避免低侧与总线/驱动长线环绕")
    if drv_ret != pwr_ret:
        d.island(drv_ret, "功率级驱动逻辑地与功率地分域独立就近立 flag")

    # Driver supply decoupling & input signals on the left of the driver (cap bank cleanly ABOVE inputs).
    if vcc_caps:
        d.parallel_bank(
            vcc_caps,
            vcc_net,
            drv_ret,
            left_x - (len(vcc_caps) - 1) * 55,
            tick((v_top + v_bot) / 2),
            55,
            v_top,
            v_bot,
        )
        wire_x = -up(-drv_box[0]) - 20
        for p in drv_vcc_pins:
            px, py = d.pos(p)
            d.path(p, (wire_x, py), (wire_x, v_top), (left_x, v_top), net=vcc_net)
        if boot_diode:
            d.path((left_x, v_top), d.terminal(boot_diode[0], vcc_net), net=vcc_net)
            d.require(*drv_vcc_pins, d.terminal(boot_diode[0], vcc_net), *[d.terminal(r, vcc_net) for r in vcc_caps])
        d.flag(vcc_net, (left_x, v_top), 90, 10)
        d.flag(drv_ret, (left_x, v_bot), 270, 10)
        left_x -= len(vcc_caps) * 55 + 25
    elif drv_vcc_pins:
        for p in drv_vcc_pins:
            pdir = d.direction(p)
            if pdir in (0, 180):
                px, py = d.pos(p)
                tip = (px + (15 if pdir == 0 else -15), py)
                d.path(p, tip, net=vcc_net)
                d.flag(vcc_net, tip, 90, 15)
            else:
                d.flag(vcc_net, p, pdir, 15)

    for p in _role_pins(d, drv, "return"):
        if d.net(p) in rails:
            pdir = d.direction(p)
            if pdir == 180:
                px, py = d.pos(p)
                tip = (px - 15, py)
                d.path(p, tip, net=d.net(p))
                d.flag(d.net(p), tip, 270, 15)
            else:
                d.flag(d.net(p), p, pdir, 15)

    # Place any remaining input pull/series resistors and port stubs cleanly.
    input_y = up(drv_box[3]) - 10
    for idx, r in enumerate(remaining):
        d.put(r, left_x - 35, input_y - idx * 45, 0)
    drv_inputs = [
        p
        for p in d.pinmap[drv]
        if p not in ho_pins + lo_pins + sw_pins + vbst_pins + drv_vcc_pins
        and d.net(p) not in rails
        and not d.net(p).startswith("$")
    ]
    for p in drv_inputs:
        in_stub = 25 if d.net(p) in cross_ports else 35
        d.port(p, d.direction(p), d.net(p), in_stub)

    # Route any remaining multi-terminal local nets safely with orthogonal A* (skipping all already-wired nets).
    done_nets = (
        {hi_bus, lo_ret, pwr_ret, drv_ret, sw_net, vcc_net, vout_net, vbst_net, ho_net, lo_net, qh_gate, ql_gate}
        | wired_gate_nets
    ) - {None}
    for net in sorted({d.net(p) for r in d.roles for p in d.pinmap[r]} - done_nets):
        pins = [p for r in d.roles for p in d.terminals(r, net)]
        if len(pins) > 1:
            connect_tree(d, net, pins, cross=10)


def _graph_role_net(graph, r, role_name):
    sem = graph.semantics[r]
    pins = sem.get("pinRoles", {}).get(role_name, [])
    if not pins:
        pins = [q for q, rl in sem.get("pins", {}).items() if rl == role_name]
    ns = {graph.nets[r + "." + q] for q in pins if (r + "." + q) in graph.nets}
    return next(iter(ns)) if len(ns) == 1 else None


def discover_h_bridge(graph, members):
    """Detect a symmetric 4-FET + 1-inductor Buck-Boost H-bridge power stage."""
    refs = set(members)
    fets = sorted(r for r in refs if graph.kind.get(r) == "fet")
    inductors = sorted(r for r in refs if graph.kind.get(r) == "inductor")
    if len(fets) != 4 or len(inductors) != 1:
        return None
    other_ics = [
        r
        for r in refs
        if r not in fets
        and r not in inductors
        and len(graph.semantics.get(r, {}).get("pins", {})) > 2
        and graph.kind.get(r) not in ("diode", "crystal")
    ]
    if other_ics:
        return None

    coil = inductors[0]
    coil_nets = []
    returns_set = set(getattr(graph, "returns", ()))
    for p in sorted(graph.nets):
        if not p.startswith(coil + "."):
            continue
        n = graph.nets.get(p)
        if not n or n in returns_set or is_return_rail(n):
            continue
        if n not in coil_nets:
            coil_nets.append(n)
    if len(coil_nets) != 2:
        return None
    sw_a, sw_b = coil_nets[0], coil_nets[1]

    fet_info = {}
    for q in fets:
        dn = _graph_role_net(graph, q, "drain")
        sn = _graph_role_net(graph, q, "source")
        gn = _graph_role_net(graph, q, "gate")
        if not (dn and sn and gn):
            return None
        fet_info[q] = (dn, sn, gn)

    left_fets = [q for q in fets if sw_a in fet_info[q][:2] and sw_b not in fet_info[q][:2]]
    right_fets = [q for q in fets if sw_b in fet_info[q][:2] and sw_a not in fet_info[q][:2]]
    if len(left_fets) != 2 or len(right_fets) != 2:
        return None

    def parse_leg(pair, sw_net):
        q1, q2 = pair
        for hi, lo in ((q1, q2), (q2, q1)):
            lo_d, lo_s, _ = fet_info[lo]
            hi_d, hi_s, _ = fet_info[hi]
            if lo_d != sw_net or not (lo_s in returns_set or is_return_rail(lo_s)):
                continue
            if hi_s == sw_net and hi_d != sw_net and not (hi_d in returns_set or is_return_rail(hi_d)):
                return dict(high=hi, low=lo, sw=sw_net, bus=hi_d, ret=lo_s, highFlipped=False)
            if hi_d == sw_net and hi_s != sw_net and not (hi_s in returns_set or is_return_rail(hi_s)):
                return dict(high=hi, low=lo, sw=sw_net, bus=hi_s, ret=lo_s, highFlipped=True)
        return None

    left_leg = parse_leg(left_fets, sw_a)
    right_leg = parse_leg(right_fets, sw_b)
    if not left_leg or not right_leg:
        return None
    return dict(
        core=sorted([coil, *fets]),
        coil=coil,
        left=left_leg,
        right=right_leg,
    )


def _orient_fet_hbridge(d, r, gate_side, drain_up=True):
    """Orient a FET so gate points outward (left=180 or right=0) and power pins align vertically."""
    drain = _role_pins(d, r, "drain")
    source = _role_pins(d, r, "source")
    gate = _role_pins(d, r, "gate")
    top_dir, bot_dir = (90, 270) if drain_up else (270, 90)

    def score_pose(angle, mirror):
        loss = 0
        for pins, wanted in ((drain, top_dir), (source, bot_dir), (gate, gate_side)):
            for p in pins:
                _, _, rot = d.mapped(p, 0)
                eff = ((180 - rot if mirror else rot) + angle) % 360
                if eff != wanted:
                    loss += 1
        return (loss, int(mirror), int(angle != 0), angle)

    best = min(
        ((score_pose(a, m), a, m) for m in (False, True) for a in (0, 90, 180, 270)),
        key=lambda x: x[0],
    )
    return best[1], best[2]


def draw_h_bridge(d):
    """Place a symmetric 4-FET + center-inductor Buck-Boost H-bridge with mirrored gate drives & bus caps."""
    meta = d.policy["hbridge"]
    coil = meta["coil"]
    left = meta["left"]
    right = meta["right"]
    rails = set(d.spec["intent"]["rails"])

    l_hi, l_lo, l_sw, l_bus, l_ret = left["high"], left["low"], left["sw"], left["bus"], left["ret"]
    r_hi, r_lo, r_sw, r_bus, r_ret = right["high"], right["low"], right["sw"], right["bus"], right["ret"]

    # Place center inductor horizontally at (0, 0), left pin -> l_sw, right pin -> r_sw.
    d.put(coil, 0, 0, d.orient(coil, l_sw, 180))
    coil_box = d.parts[d.roles[coil]]["bbox"]
    for p in d.pinmap[coil]:
        n = d.net(p)
        if n in rails and n not in (l_sw, r_sw):
            pdir = d.direction(p)
            px, py = d.pos(p)
            tip = (px, py - 15) if pdir in (0, 180) else (px, py + (15 if pdir == 90 else -15))
            d.path(p, tip, net=n)
            d.flag(n, tip, 270, 10)

    l_hi_pose = _orient_fet_hbridge(d, l_hi, 180, not left["highFlipped"])
    l_lo_pose = _orient_fet_hbridge(d, l_lo, 180, True)
    r_hi_pose = _orient_fet_hbridge(d, r_hi, 0, not right["highFlipped"])
    r_lo_pose = _orient_fet_hbridge(d, r_lo, 0, True)

    boxes0 = {
        r: d.symbol(r, pose[0])[0]
        for r, pose in (
            (l_hi, l_hi_pose),
            (l_lo, l_lo_pose),
            (r_hi, r_hi_pose),
            (r_lo, r_lo_pose),
        )
    }
    max_fet_half_w = max(max(-b[0], b[2]) for b in boxes0.values())
    max_hi_bot = max(-boxes0[l_hi][1], -boxes0[r_hi][1])
    max_lo_top = max(boxes0[l_lo][3], boxes0[r_lo][3])

    leg_offset = tick(max(up(-coil_box[0]), up(coil_box[2])) + 45 + max_fet_half_w)
    hi_y = tick(75 + max_hi_bot)
    lo_y = -tick(65 + max_lo_top)

    d.put(l_hi, -leg_offset, hi_y, *l_hi_pose)
    d.put(l_lo, -leg_offset, lo_y, *l_lo_pose)
    d.put(r_hi, leg_offset, hi_y, *r_hi_pose)
    d.put(r_lo, leg_offset, lo_y, *r_lo_pose)

    l_hi_top = _role_pins(d, l_hi, "source" if left["highFlipped"] else "drain")
    l_hi_sw = _role_pins(d, l_hi, "drain" if left["highFlipped"] else "source")
    l_lo_sw = _role_pins(d, l_lo, "drain")
    l_lo_bot = _role_pins(d, l_lo, "source")

    r_hi_top = _role_pins(d, r_hi, "source" if right["highFlipped"] else "drain")
    r_hi_sw = _role_pins(d, r_hi, "drain" if right["highFlipped"] else "source")
    r_lo_sw = _role_pins(d, r_lo, "drain")
    r_lo_bot = _role_pins(d, r_lo, "source")

    # Unified top bus rails and bottom return rails across both mirrored legs.
    hi_rail_y = tick(max(d.pos(p)[1] for p in l_hi_top + r_hi_top) + 30)
    lo_gate_min_y = min(d.pos(_role_pins(d, f, "gate")[0])[1] for f in (l_lo, r_lo))
    lo_rail_y = tick(min(min(d.pos(p)[1] for p in l_lo_bot + r_lo_bot) - 45, lo_gate_min_y - 65))

    d.shared_rail(l_hi_top, "x", hi_rail_y, net=l_bus)
    d.shared_rail(r_hi_top, "x", hi_rail_y, net=r_bus)
    d.shared_rail(l_lo_bot, "x", lo_rail_y, net=l_ret)
    d.shared_rail(r_lo_bot, "x", lo_rail_y, net=r_ret)

    # Connect SW spines cleanly on the inner side of each leg toward the center inductor.
    l_hi_gate_y = d.pos(_role_pins(d, l_hi, "gate")[0])[1]
    l_sw_hi_y = tick(min(min(d.pos(p)[1] for p in l_hi_sw) - 20, l_hi_gate_y - 65))
    l_sw_lo_y = tick(max(d.pos(p)[1] for p in l_lo_sw) + 20)
    l_sw_inner_x = max(d.pos(p)[0] for p in l_hi_sw + l_lo_sw)
    d.shared_rail(l_hi_sw, "x", l_sw_hi_y, net=l_sw)
    d.shared_rail(l_lo_sw, "x", l_sw_lo_y, net=l_sw)
    d.path((l_sw_inner_x, l_sw_hi_y), (l_sw_inner_x, l_sw_lo_y), net=l_sw)
    l_coil_pin = d.terminals(coil, l_sw)[0]
    lx_coil, ly_coil = d.pos(l_coil_pin)
    d.path((l_sw_inner_x, ly_coil), l_coil_pin, net=l_sw)
    d.require(*(l_hi_sw + l_lo_sw + [l_coil_pin]))

    r_hi_gate_y = d.pos(_role_pins(d, r_hi, "gate")[0])[1]
    r_sw_hi_y = tick(min(min(d.pos(p)[1] for p in r_hi_sw) - 20, r_hi_gate_y - 65))
    r_sw_lo_y = tick(max(d.pos(p)[1] for p in r_lo_sw) + 20)
    r_sw_inner_x = min(d.pos(p)[0] for p in r_hi_sw + r_lo_sw)
    d.shared_rail(r_hi_sw, "x", r_sw_hi_y, net=r_sw)
    d.shared_rail(r_lo_sw, "x", r_sw_lo_y, net=r_sw)
    d.path((r_sw_inner_x, r_sw_hi_y), (r_sw_inner_x, r_sw_lo_y), net=r_sw)
    r_coil_pin = d.terminals(coil, r_sw)[0]
    rx_coil, ry_coil = d.pos(r_coil_pin)
    d.path((r_sw_inner_x, ry_coil), r_coil_pin, net=r_sw)
    d.require(*(r_hi_sw + r_lo_sw + [r_coil_pin]))

    # Classify passives in the H-bridge zone.
    core_set = set(meta["core"])
    passives = sorted(r for r in d.roles if r not in core_set and len(d.pinmap[r]) == 2)
    used = set()

    gate_info = []
    for fet, side_dir, sw_net, ret_net, sw_hi_y_val in (
        (l_hi, 180, l_sw, l_ret, l_sw_hi_y),
        (l_lo, 180, l_sw, l_ret, lo_rail_y),
        (r_hi, 0, r_sw, r_ret, r_sw_hi_y),
        (r_lo, 0, r_sw, r_ret, lo_rail_y),
    ):
        g_pin = _role_pins(d, fet, "gate")[0]
        g_net = d.net(g_pin)
        pd_list = [
            r
            for r in passives
            if r not in used and d.networks(r) == {g_net, sw_net if fet in (l_hi, r_hi) else ret_net}
        ]
        used.update(pd_list)
        ser_list = [
            r
            for r in passives
            if r not in used
            and g_net in d.networks(r)
            and d.other(r, g_net) not in (sw_net, ret_net, l_bus, r_bus)
        ]
        used.update(ser_list)
        gate_info.append((fet, side_dir, g_pin, g_net, pd_list, ser_list, sw_net if fet in (l_hi, r_hi) else ret_net, sw_hi_y_val))

    l_bus_caps = [r for r in passives if r not in used and d.networks(r) == {l_bus, l_ret}]
    used.update(l_bus_caps)
    r_bus_caps = [r for r in passives if r not in used and d.networks(r) == {r_bus, r_ret}]
    used.update(r_bus_caps)

    wired_nets = {l_sw, r_sw, l_bus, r_bus, l_ret, r_ret}
    left_outer_x = min(d.parts[d.roles[l_hi]]["bbox"][0], d.parts[d.roles[l_lo]]["bbox"][0])
    right_outer_x = max(d.parts[d.roles[r_hi]]["bbox"][2], d.parts[d.roles[r_lo]]["bbox"][2])

    # Place gate pulldowns and outward series gate drive resistors.
    for fet, side_dir, g_pin, g_net, pd_list, ser_list, pd_ret, pd_y in gate_info:
        wired_nets.add(g_net)
        gx, gy = d.pos(g_pin)
        sign = -1 if side_dir == 180 else 1
        cur_x = gx
        if pd_list:
            pd_r = pd_list[0]
            px = tick(gx + sign * 25)
            pd_rot = d.orient(pd_r, g_net, 90 if gy > pd_y else 270)
            pd_y_center = tick((gy + pd_y) / 2)
            # Ensure vertical pin-exit clearance (>= 10u) at both top and bottom ends of the vertical pulldown.
            sym_pins = d.symbol(pd_r, pd_rot)[1]
            pin_half_h = max(abs(pv[1]) for pv in sym_pins.values())
            if gy > pd_y:
                pd_y_center = min(pd_y_center, tick(gy - 10 - pin_half_h))
                pd_y_center = max(pd_y_center, tick(pd_y + 10 + pin_half_h))
            else:
                pd_y_center = max(pd_y_center, tick(gy + 10 + pin_half_h))
                pd_y_center = min(pd_y_center, tick(pd_y - 10 - pin_half_h))
            d.put(pd_r, px, pd_y_center, pd_rot)
            d.path(g_pin, (px, gy), d.terminal(pd_r, g_net), net=g_net)
            d.path(d.terminal(pd_r, pd_ret), (px, pd_y), net=pd_ret)
            if fet in (l_hi, r_hi):
                d.path((px, pd_y), (min(d.pos(p)[0] for p in (l_hi_sw if fet == l_hi else r_hi_sw)), pd_y), net=pd_ret)
            else:
                d.path((px, pd_y), (min(d.pos(p)[0] for p in (l_lo_bot if fet == l_lo else r_lo_bot)), pd_y), net=pd_ret)
            d.require(g_pin, d.terminal(pd_r, g_net))
            cur_x = px
        if ser_list:
            ser_r = ser_list[0]
            inward_dir = 0 if side_dir == 180 else 180
            rx = tick(cur_x + sign * 45)
            d.put(ser_r, rx, gy, d.orient(ser_r, g_net, inward_dir))
            d.path((cur_x, gy) if pd_list else g_pin, d.terminal(ser_r, g_net), net=g_net)
            d.require(g_pin, d.terminal(ser_r, g_net))
            drv_net = d.other(ser_r, g_net)
            wired_nets.add(drv_net)
            out_t = d.terminal(ser_r, drv_net)
            d.port(out_t, side_dir, drv_net, 20)
            is_cp = drv_net in (d.spec["intent"].get("cross_ports") or {})
            port_span = (20 + max(65, 35 + len(drv_net) * 7)) if is_cp else (25 + len(drv_net) * 8)
            tx = d.pos(out_t)[0] + sign * port_span
            if side_dir == 180:
                left_outer_x = min(left_outer_x, tx)
            else:
                right_outer_x = max(right_outer_x, tx)
        else:
            d.port((cur_x, gy) if pd_list else g_pin, side_dir, g_net, 25)
            is_cp = g_net in (d.spec["intent"].get("cross_ports") or {})
            port_span = (25 + max(65, 35 + len(g_net) * 7)) if is_cp else (35 + len(g_net) * 8)
            tx = cur_x + sign * port_span
            if side_dir == 180:
                left_outer_x = min(left_outer_x, tx)
            else:
                right_outer_x = max(right_outer_x, tx)

    # Place symmetric left & right bus decoupling banks outside the gate ports.
    if l_bus_caps:
        pitch = max(d.pitch, 55)
        l_end_x = tick(left_outer_x - 30)
        l_start_x = l_end_x - (len(l_bus_caps) - 1) * pitch
        d.parallel_bank(l_bus_caps, l_bus, l_ret, l_start_x, tick((hi_rail_y + lo_rail_y) / 2), pitch, hi_rail_y, lo_rail_y)
        d.path((l_end_x, hi_rail_y), (min(d.pos(p)[0] for p in l_hi_top), hi_rail_y), net=l_bus)
        d.path((l_end_x, lo_rail_y), (min(d.pos(p)[0] for p in l_lo_bot), lo_rail_y), net=l_ret)
        d.flag(l_bus, (l_start_x, hi_rail_y), 90, 10)
        d.flag(l_ret, (l_start_x, lo_rail_y), 270, 10)
        d.require(*l_hi_top, *[d.terminal(r, l_bus) for r in l_bus_caps])
        d.require(*l_lo_bot, *[d.terminal(r, l_ret) for r in l_bus_caps])
    else:
        d.flag(l_bus, (min(d.pos(p)[0] for p in l_hi_top), hi_rail_y), 90, 10)
        d.flag(l_ret, (min(d.pos(p)[0] for p in l_lo_bot), lo_rail_y), 270, 10)

    if r_bus_caps:
        pitch = max(d.pitch, 55)
        r_start_x = tick(right_outer_x + 30)
        r_end_x = d.parallel_bank(r_bus_caps, r_bus, r_ret, r_start_x, tick((hi_rail_y + lo_rail_y) / 2), pitch, hi_rail_y, lo_rail_y)
        d.path((max(d.pos(p)[0] for p in r_hi_top), hi_rail_y), (r_start_x, hi_rail_y), net=r_bus)
        d.path((max(d.pos(p)[0] for p in r_lo_bot), lo_rail_y), (r_start_x, lo_rail_y), net=r_ret)
        d.flag(r_bus, (r_end_x, hi_rail_y), 90, 10)
        d.flag(r_ret, (r_end_x, lo_rail_y), 270, 10)
        d.require(*r_hi_top, *[d.terminal(r, r_bus) for r in r_bus_caps])
        d.require(*r_lo_bot, *[d.terminal(r, r_ret) for r in r_bus_caps])
    else:
        d.flag(r_bus, (max(d.pos(p)[0] for p in r_hi_top), hi_rail_y), 90, 10)
        d.flag(r_ret, (max(d.pos(p)[0] for p in r_lo_bot), lo_rail_y), 270, 10)

    d.island(l_ret, "H桥功率级左右回流地就近立 flag，避免强电流长线环绕")
    if r_ret != l_ret:
        d.island(r_ret, "H桥功率级左右回流地就近立 flag，避免强电流长线环绕")

    for net in sorted({d.net(p) for r in d.roles for p in d.pinmap[r]} - wired_nets):
        pins = [p for r in d.roles for p in d.terminals(r, net)]
        if len(pins) > 1:
            connect_tree(d, net, pins, cross=10)
