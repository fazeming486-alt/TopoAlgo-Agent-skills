"""Hybrid IC fanout zone solver: direct local decoupling/passives + clean stepped signal labels."""

from collections import defaultdict
from math import ceil

from orthogonal import connect_tree, move, tick, up


def _textwidth(s):
    return max(10, ceil(sum(8 if ord(c) > 255 else 4.65 for c in s)))


def _is_passive_two_pin(d, r):
    return len(d.pinmap[r]) == 2 and d.card_kind(r) in ("resistor", "capacitor", "inductor", "diode")


def fanout_ic(d):
    """Place a central IC with grouped rails, local passives/decoupling and labelled signal stubs."""
    core = d.core
    rails = set(d.spec["intent"]["rails"])
    returns = set(d.spec["intent"].get("returns", [d.common]))

    d.put(core, 0, 0, 0)
    body = d.parts[d.roles[core]]["bbox"]

    # Only keep rail-to-return decoupling passives assigned to top-corner supply/return pins in owned_by_pin;
    # pin-owned decoupling caps on middle/lower supply pins (e.g. single-pin VDDA) attach directly on the pin side
    # so they stay wired to their owner pin instead of detaching into a bottom bank.
    core_pins_by_key = {d.key(p): p for p in d.pinmap[core]}
    role_by_ref = {k: r for r, k in d.roles.items()}
    core_by_angle_init = defaultdict(list)
    for p in d.pinmap[core]:
        core_by_angle_init[d.direction(p)].append(p)
    top_corner_rail_pins = set()
    for ang in (180, 0):
        ordered_init = sorted(core_by_angle_init[ang], key=lambda k: -d.pos(k)[1])
        if not ordered_init:
            continue
        upper_cut_init = max(d.pos(p)[1] for p in ordered_init) - 40
        for p in ordered_init:
            if d.net(p) in rails and d.pos(p)[1] >= upper_cut_init:
                top_corner_rail_pins.add(p)
            else:
                break
    owned_by_pin = defaultdict(list)
    pin_owned_side_caps = defaultdict(list)
    for role, pin in d.pinOwners.items():
        pass_role = role_by_ref.get(role)
        core_pin = core_pins_by_key.get(pin)
        if not pass_role or pass_role == core or not core_pin:
            continue
        ns = d.networks(pass_role)
        if d.net(core_pin) in rails and _is_passive_two_pin(d, pass_role) and ns <= rails and ns & returns:
            if core_pin in top_corner_rail_pins:
                owned_by_pin[pin].append(pass_role)
            else:
                pin_owned_side_caps[core_pin].append((pass_role, d.net(core_pin)))

    owned_roles = {r for rs in owned_by_pin.values() for r in rs} | {
        r for items in pin_owned_side_caps.values() for r, _ in items
    }
    other_roles = [r for r in d.roles if r != core and r not in owned_roles]

    # Separate rail-only shared caps, crystal resonator tanks, and pin-attached local passives.
    shared_caps = []
    local_passives = []
    for r in other_roles:
        ns = d.networks(r)
        if _is_passive_two_pin(d, r) and ns <= rails and (ns & returns) and (ns - returns):
            shared_caps.append(r)
        else:
            local_passives.append(r)

    core_pins_by_net = defaultdict(list)
    for p in d.pinmap[core]:
        core_pins_by_net[d.net(p)].append(p)

    # Detect crystal oscillator tanks (2-pin or 4-pin crystal + dual load caps + optional feedback R).
    crystal_tanks = []
    crystal_used = set()
    crystal_core_pins = set()
    for y_role in local_passives:
        if y_role in crystal_used or d.semantics_of(y_role).get("category") != "crystal":
            continue
        xtal_nets = [n for n in sorted(d.networks(y_role)) if n not in rails]
        if len(xtal_nets) != 2 or not all(core_pins_by_net.get(n) for n in xtal_nets):
            continue
        p_a = core_pins_by_net[xtal_nets[0]][0]
        p_b = core_pins_by_net[xtal_nets[1]][0]
        if d.direction(p_a) != d.direction(p_b) or d.direction(p_a) not in (0, 180):
            continue
        tank_roles = {y_role}
        load_caps = {}
        fb_res = []
        for net_x in xtal_nets:
            hits = [
                r for r in local_passives
                if r not in tank_roles and d.card_kind(r) == "capacitor"
                and (d.networks(r) & returns) and (d.networks(r) - returns) == {net_x}
            ]
            if hits:
                load_caps[net_x] = hits[0]
                tank_roles.add(hits[0])
        for r in local_passives:
            if r not in tank_roles and d.card_kind(r) == "resistor" and d.networks(r) == set(xtal_nets):
                fb_res.append(r)
                tank_roles.add(r)
        crystal_used.update(tank_roles)
        crystal_core_pins.update([p_a, p_b])
        crystal_tanks.append(dict(crystal=y_role, nets=xtal_nets, pins=[p_a, p_b], caps=load_caps, fb=fb_res))

    local_passives = [r for r in local_passives if r not in crystal_used]

    # Pre-scan horizontal pins by side so differential pairs and stub lengths are known up front.
    by_angle = defaultdict(list)
    for p in d.pinmap[core]:
        by_angle[d.direction(p)].append(p)

    # Detect two-wire differential pairs (cross termination, bias resistors, and optional 3+ pin TVS/ESD)
    # on the same horizontal side BEFORE assigning single-pin passives.
    side_nonrail_all = defaultdict(list)
    for angle in (0, 180):
        for p in by_angle[angle]:
            n = d.net(p)
            if n not in rails and not n.startswith("$") and p not in crystal_core_pins:
                side_nonrail_all[n].append((angle, p))

    diff_ladders = []
    bridge_terms = []
    bridge_pins = set()
    diff_used = set()
    seen_pairs = set()
    for r in list(local_passives):
        if r in diff_used:
            continue
        ns = d.networks(r)
        sig_ns = sorted(ns - rails)
        is_cross = len(ns) == 2 and not (ns & rails)
        is_tvs = len(ns) >= 3 and len(sig_ns) == 2 and (
            d.card_kind(r) == "diode" or (len(d.pinmap[r]) <= 6 and bool(ns & rails))
        )
        if not (is_cross or is_tvs):
            continue
        n_a, n_b = sig_ns
        if len(side_nonrail_all[n_a]) != 1 or len(side_nonrail_all[n_b]) != 1:
            continue
        ang_a, pa = side_nonrail_all[n_a][0]
        ang_b, pb = side_nonrail_all[n_b][0]
        if ang_a != ang_b or (pa, pb) in seen_pairs or (pb, pa) in seen_pairs:
            continue
        (p_hi, (_, _)), (p_lo, (_, _)) = sorted(
            [(pa, d.pos(pa)), (pb, d.pos(pb))], key=lambda item: -item[1][1]
        )
        n_hi, n_lo = d.net(p_hi), d.net(p_lo)
        pair_set = {n_hi, n_lo}
        cross_parts = [
            q for q in local_passives
            if q not in diff_used and d.networks(q) == pair_set
        ]
        tvs_parts = [
            q for q in local_passives
            if q not in diff_used
            and len(d.networks(q)) >= 3
            and (d.networks(q) - rails) == pair_set
            and (d.card_kind(q) == "diode" or (len(d.pinmap[q]) <= 6 and bool(d.networks(q) & rails)))
        ]
        bias_hi = [
            q for q in local_passives
            if q not in diff_used and len(d.networks(q)) == 2 and n_hi in d.networks(q) and (d.networks(q) & rails)
        ]
        bias_lo = [
            q for q in local_passives
            if q not in diff_used and len(d.networks(q)) == 2 and n_lo in d.networks(q) and (d.networks(q) & rails)
        ]
        seen_pairs.add((p_hi, p_lo))
        group_all = cross_parts + tvs_parts + bias_hi + bias_lo
        diff_used.update(group_all)
        bridge_pins.update((p_hi, p_lo))
        if len(cross_parts) == 1 and not tvs_parts and not bias_hi and not bias_lo:
            bridge_terms.append((cross_parts[0], ang_a, p_hi, p_lo))
        else:
            diff_ladders.append(
                dict(
                    angle=ang_a,
                    p_hi=p_hi,
                    p_lo=p_lo,
                    n_hi=n_hi,
                    n_lo=n_lo,
                    cross=cross_parts,
                    tvs=tvs_parts,
                    bias_hi=bias_hi,
                    bias_lo=bias_lo,
                )
            )

    local_passives = [r for r in local_passives if r not in diff_used]

    # Map which core pins connect to remaining local passives (prefer anonymous $ nets first).
    passive_by_pin = defaultdict(list)
    for cp, items in pin_owned_side_caps.items():
        passive_by_pin[cp].extend(items)
    passive_sibling_pins = set()
    chain_by_pin = defaultdict(list)
    unattached_passives = []

    for r in local_passives:
        ns = d.networks(r)
        anon_hits = [n for n in ns if n.startswith("$") and core_pins_by_net.get(n)]
        sig_hits = [n for n in ns if n not in rails and core_pins_by_net.get(n)]
        hit_net = anon_hits[0] if anon_hits else (sig_hits[0] if len(sig_hits) == 1 else None)
        if hit_net:
            primary_pin = core_pins_by_net[hit_net][0]
            passive_by_pin[primary_pin].append((r, hit_net))
            for sib in core_pins_by_net[hit_net][1:]:
                if d.direction(sib) == d.direction(primary_pin):
                    passive_sibling_pins.add(sib)
        else:
            unattached_passives.append(r)

    # Trace unambiguous linear multi-hop series extensions (e.g. MCU_PIN -> R_led -> $led -> LED -> GND).
    tail_chain = {}
    for p, items in passive_by_pin.items():
        for r, hit_net in items:
            steps = []
            cur_r = r
            cur_in = hit_net
            while True:
                mid_net = d.other(cur_r, cur_in)
                if not mid_net.startswith("$") or core_pins_by_net.get(mid_net):
                    break
                nxt = [q for q in unattached_passives if mid_net in d.networks(q)]
                if len(nxt) != 1:
                    break
                q = nxt[0]
                unattached_passives.remove(q)
                steps.append((q, mid_net))
                cur_r = q
                cur_in = mid_net
            if steps:
                tail_chain[r] = steps

    cross_ports = d.spec["intent"].get("cross_ports") or {}
    max_label_len = {}
    max_port_reach = {}
    for angle in (0, 180):
        inline_labels = [
            _textwidth(d.net(p))
            for p in by_angle[angle]
            if not d.net(p).startswith("$")
            and d.net(p) not in rails
            and d.net(p) not in cross_ports
            and p not in passive_by_pin
            and p not in passive_sibling_pins
            and p not in crystal_core_pins
            and p not in bridge_pins
        ]
        port_labels = [
            _textwidth(d.net(p))
            for p in by_angle[angle]
            if d.net(p) in cross_ports
            and d.net(p) not in rails
            and p not in passive_by_pin
            and p not in passive_sibling_pins
            and p not in crystal_core_pins
            and p not in bridge_pins
        ]
        # EasyEDA places Net Name centered at wire midpoint; +30 gives clean wire shoulders without oversized tails.
        max_label_len[angle] = max([50] + [up(w + 30) for w in inline_labels])
        # High-density cross-page netports use compact 25u stubs + ~30u chevron + port text clearance.
        max_port_reach[angle] = max([0] + [55 + up(w * 1.35 + 24) for w in port_labels])

    # Place horizontal signal stubs and collect rail pins by side.
    # Handle passive_by_pin and crystal_core_pins FIRST so they do not get redundant anon stubs or A* re-routes.
    rail_pins = defaultdict(list)  # (angle, net) -> [pin, ...]
    anon_stubs = {}
    wired_anon_nets = set()
    side_signal_reach = {}
    side_long_stub_ys = {0: set(), 180: set()}
    for angle in (0, 180):
        s = 1 if angle == 0 else -1
        stub_len = max_label_len[angle]
        plain_by_net = defaultdict(list)
        for p in sorted(by_angle[angle], key=lambda k: -d.pos(k)[1]):
            n = d.net(p)
            if p in passive_by_pin or p in passive_sibling_pins or p in crystal_core_pins or p in bridge_pins:
                anon_stubs[p] = d.pos(p)
                continue
            if n in rails:
                rail_pins[(angle, n)].append(p)
                continue
            if n.startswith("$"):
                px, py = d.pos(p)
                tip = (px + s * 15, py)
                d.path(p, tip, net=n)
                anon_stubs[p] = tip
                continue
            plain_by_net[n].append(p)

        multi_nets = [n for n, ps in plain_by_net.items() if len(ps) > 1]
        if not plain_by_net:
            # No plain labeled signal stubs on this side: keep rail flags & downstream ladders compact next to the body.
            side_signal_reach[angle] = (up(body[2]) + 10) if s > 0 else (-up(-body[0]) - 10)
        elif not multi_nets:
            has_inline = any(n not in cross_ports for n in plain_by_net)
            for n, ps in plain_by_net.items():
                p = ps[0]
                if n in cross_ports:
                    # Compact 25u short stub + aligned native netport (AD9288 high-density paradigm).
                    d.port(p, angle, n, length=25)
                else:
                    d.path(p, move(d.pos(p), angle, stub_len), net=n, label=True)
                side_long_stub_ys[angle].add(d.pos(p)[1])
            reach = max(stub_len if has_inline else 0, max_port_reach[angle])
            pin_edge_x = (
                max(d.pos(ps[0])[0] for ps in plain_by_net.values())
                if s > 0
                else min(d.pos(ps[0])[0] for ps in plain_by_net.values())
            )
            side_signal_reach[angle] = tick(pin_edge_x + s * reach)
        else:
            pin_edge_x = (
                max(d.pos(p)[0] for ps in plain_by_net.values() for p in ps)
                if s > 0
                else min(d.pos(p)[0] for ps in plain_by_net.values() for p in ps)
            )
            outer_x = tick(pin_edge_x + s * (15 + 10 * len(multi_nets)))
            label_end_x = tick(outer_x + s * stub_len)
            for idx_m, n in enumerate(multi_nets):
                ps = plain_by_net[n]
                join_x = tick(pin_edge_x + s * (15 + 10 * idx_m))
                ys = [d.pos(p)[1] for p in ps]
                y_top, y_bot = max(ys), min(ys)
                for p in ps:
                    d.path(p, (join_x, d.pos(p)[1]), net=n)
                d.path((join_x, y_top), (join_x, y_bot), net=n)
                d.path((join_x, y_top), (outer_x, y_top), net=n)
                d.path((outer_x, y_top), (label_end_x, y_top), net=n, label=True)
                side_long_stub_ys[angle].add(y_top)
                d.require(*ps)
            for n, ps in plain_by_net.items():
                if len(ps) == 1:
                    p = ps[0]
                    py = d.pos(p)[1]
                    d.path(p, (outer_x, py), net=n)
                    d.path((outer_x, py), (label_end_x, py), net=n, label=True)
                    side_long_stub_ys[angle].add(py)
            side_signal_reach[angle] = label_end_x

    # Vertical (90/270) pins, if any on the symbol.
    for angle in (90, 270):
        s = 1 if angle == 90 else -1
        pins = sorted(by_angle[angle], key=lambda k: d.pos(k)[0])
        for idx, p in enumerate(pins):
            n = d.net(p)
            if n in rails:
                rail_pins[(angle, n)].append(p)
            elif p in passive_by_pin:
                anon_stubs[p] = d.pos(p)
            elif n.startswith("$"):
                tip = move(d.pos(p), angle, 15)
                d.path(p, tip, net=n)
                anon_stubs[p] = tip
            else:
                px, py = d.pos(p)
                dy = 25 + 15 * idx
                end = (px, py + s * dy)
                d.path(p, end, net=n)
                d.port(end, angle, n, 25)

    # Identify decoupling capacitors grouped by exact (supply_net, return_net) domain so multi-rail
    # and dual-ground/isolated zones (e.g. PGND vs GND-O, VDD_3V3 vs VDDA) never mix return domains.
    all_owned = [r for rs in owned_by_pin.values() for r in rs] + shared_caps
    domain_caps = defaultdict(list)
    for r in all_owned:
        nets_r = d.networks(r)
        ret_cands = sorted(nets_r & returns)
        sup_cands = sorted(nets_r - returns)
        if not sup_cands:
            continue
        ret_n = ret_cands[0] if ret_cands else d.common
        domain_caps[(sup_cands[0], ret_n)].append(r)

    primary_domain = None
    if domain_caps:
        primary_domain = max(
            domain_caps,
            key=lambda dom: (
                any(r in owned_roles for r in domain_caps[dom]),
                len(domain_caps[dom]),
                dom,
            ),
        )

    top_bank_pins = set()
    used_sides = {
        0: side_signal_reach.get(0, up(body[2]) + max_label_len[0]),
        180: side_signal_reach.get(180, -up(-body[0]) - max_label_len[180]),
    }
    bank_y_bot = -up(-body[1]) - 65
    placed_bank_caps = set()
    top_bank_occupied = False

    if primary_domain:
        bank_supply, bank_return = primary_domain
        primary_caps = domain_caps[primary_domain]
        cap_pitch = 55

        # Decide between a compact direct-wired top bank vs. standalone parallel decoupling banks:
        # Only direct-wire when primary domain caps have explicit pin-level ownership (owned_roles);
        # zone-level shared decoupling banks render as clean standalone parallel banks below.
        top_blocks_by_angle = {}
        for angle in (180, 0):
            ordered_ang = sorted(by_angle[angle], key=lambda k: -d.pos(k)[1])
            if not ordered_ang:
                continue
            upper_cut = max(d.pos(p)[1] for p in ordered_ang) - 40
            tb = []
            for p in ordered_ang:
                if d.net(p) in (bank_supply, bank_return) and d.pos(p)[1] >= upper_cut:
                    tb.append(p)
                else:
                    break
            if tb:
                top_blocks_by_angle[angle] = tb

        direct_top_bank = (
            any(r in owned_roles for r in primary_caps)
            and bool(top_blocks_by_angle)
            and any(d.net(p) == bank_supply for tb in top_blocks_by_angle.values() for p in tb)
        )

        if direct_top_bank:
            # Attach the top-corner decoupling bank directly beside the side owning primary_caps
            # (or the richest supply+return side) instead of wrapping wires over the IC top.
            owner_angs = {
                d.direction(core_pins_by_key[pin])
                for pin, rs in owned_by_pin.items()
                if pin in core_pins_by_key and any(r in primary_caps for r in rs)
            }
            xtal_angs = {d.direction(t["pins"][0]) for t in crystal_tanks}
            cand_angs = [a for a, tb in top_blocks_by_angle.items() if any(d.net(p) == bank_supply for p in tb)]
            if len(owner_angs) == 1 and next(iter(owner_angs)) in cand_angs:
                best_ang = next(iter(owner_angs))
            else:
                best_ang = max(
                    cand_angs,
                    key=lambda a: (
                        a in owner_angs,
                        a not in xtal_angs,
                        any(d.net(p) == bank_return for p in top_blocks_by_angle[a]),
                        len(top_blocks_by_angle[a]),
                        1 if a == 0 else 0,
                    ),
                )
            top_block = top_blocks_by_angle[best_ang]
            s_tb = 1 if best_ang == 0 else -1
            sup_top = [p for p in top_block if d.net(p) == bank_supply]
            ret_top = [p for p in top_block if d.net(p) == bank_return]
            sup_y_max = max(d.pos(p)[1] for p in sup_top)
            ret_y_min = min(d.pos(p)[1] for p in ret_top) if ret_top else (sup_y_max - 15)
            below_ys = [
                d.pos(p)[1]
                for p in by_angle[best_ang]
                if p not in top_block and d.pos(p)[1] < min(d.pos(q)[1] for q in top_block)
            ]
            highest_below = max(below_ys) if below_ys else (ret_y_min - 60)
            n_caps = len(primary_caps)
            if best_ang in xtal_angs:
                # When a crystal tank occupies the same side, center the decoupling bank cleanly above the IC body
                # so it never collides with an upward-shifted crystal tank while still anchoring only to best_ang.
                bank_bot_y = up(body[3]) + 50
                bank_top_y = bank_bot_y + 60
                bx = tick(-((n_caps - 1) * cap_pitch) / 2)
                end_x = d.parallel_bank(
                    primary_caps, bank_supply, bank_return, bx, tick((bank_top_y + bank_bot_y) / 2), cap_pitch, bank_top_y, bank_bot_y
                )
                center_x = tick((bx + end_x) / 2)
                d.flag(bank_supply, (center_x, bank_top_y), 90, 15)
                d.flag(bank_return, (center_x, bank_bot_y), 270, 15)
                inner_edge_x = bx if s_tb < 0 else end_x
                entry_x_ret = (-up(-body[0]) - 20) if s_tb < 0 else (up(body[2]) + 20)
                entry_x_sup = entry_x_ret + s_tb * 10
                placed_bank_caps.update(primary_caps)
                top_bank_occupied = True
                req_sup = [d.terminal(r, bank_supply) for r in primary_caps]
                req_ret = [d.terminal(r, bank_return) for r in primary_caps]
                for p in sup_top:
                    px, py = d.pos(p)
                    d.path(p, (entry_x_sup, py), (entry_x_sup, bank_top_y), (inner_edge_x, bank_top_y), net=bank_supply)
                    req_sup.append(p)
                    top_bank_pins.add(p)
                for p in ret_top:
                    px, py = d.pos(p)
                    d.path(p, (entry_x_ret, py), (entry_x_ret, bank_bot_y), (inner_edge_x, bank_bot_y), net=bank_return)
                    req_ret.append(p)
                    top_bank_pins.add(p)
                if len(req_sup) > len(primary_caps):
                    d.require(*req_sup)
                if len(req_ret) > len(primary_caps):
                    d.require(*req_ret)
                top_bank_y_bands = {}
            else:
                bank_bot_y = tick(max(ret_y_min - 15, highest_below + 45))
                bank_top_y = tick(max(sup_y_max + 15, bank_bot_y + 60))
                inner_x = (up(body[2]) + 55) if s_tb > 0 else (-up(-body[0]) - 55)
                bx = inner_x if s_tb > 0 else (inner_x - (n_caps - 1) * cap_pitch)
                end_x = d.parallel_bank(
                    primary_caps, bank_supply, bank_return, bx, tick((bank_top_y + bank_bot_y) / 2), cap_pitch, bank_top_y, bank_bot_y
                )
                inner_edge_x = bx if s_tb > 0 else end_x
                outer_edge_x = end_x if s_tb > 0 else bx
                entry_x_sup = inner_edge_x - s_tb * 35
                entry_x_ret = inner_edge_x - s_tb * 25
                d.flag(bank_supply, (entry_x_sup, bank_top_y), 90, 15)
                d.flag(bank_return, (outer_edge_x, bank_bot_y), 270, 15)
                placed_bank_caps.update(primary_caps)
                top_bank_occupied = True

                req_sup = [d.terminal(r, bank_supply) for r in primary_caps]
                req_ret = [d.terminal(r, bank_return) for r in primary_caps]
                for p in sup_top:
                    px, py = d.pos(p)
                    d.path(p, (entry_x_sup, py), (entry_x_sup, bank_top_y), (inner_edge_x, bank_top_y), net=bank_supply)
                    req_sup.append(p)
                    top_bank_pins.add(p)
                for p in ret_top:
                    px, py = d.pos(p)
                    d.path(p, (entry_x_ret, py), (entry_x_ret, bank_bot_y), (inner_edge_x, bank_bot_y), net=bank_return)
                    req_ret.append(p)
                    top_bank_pins.add(p)
                if len(req_sup) > len(primary_caps):
                    d.require(*req_sup)
                if len(req_ret) > len(primary_caps):
                    d.require(*req_ret)
                # Reserve top-corner bank Y-band on best_ang so subsequent rail/passive routing stays clear.
                top_bank_y_bands = {best_ang: (bank_bot_y - 30, bank_top_y + 30)}
        else:
            top_bank_y_bands = {}

    # Lay out all remaining (or all standalone) decoupling domains cleanly as centered parallel banks,
    # grouped strictly by (supply_net, return_net), wrapping >6-cap domains into neat sub-rows.
    standalone_chunks = []
    for (sup_n, ret_n), caps in sorted(domain_caps.items(), key=lambda item: (-len(item[1]), item[0])):
        rem = [r for r in caps if r not in placed_bank_caps]
        for i in range(0, len(rem), 6):
            standalone_chunks.append((sup_n, ret_n, rem[i : i + 6]))

    if standalone_chunks:
        cap_pitch = 55
        domain_gap = 85
        max_row_w = 660
        rows = []
        cur_row = []
        cur_w = 0
        for sup_n, ret_n, chunk in standalone_chunks:
            cw = max(0, (len(chunk) - 1) * cap_pitch)
            add_w = cw if not cur_row else (domain_gap + cw)
            if cur_row and cur_w + add_w > max_row_w:
                rows.append((cur_row, cur_w))
                cur_row = [(sup_n, ret_n, chunk, cw)]
                cur_w = cw
            else:
                cur_row.append((sup_n, ret_n, chunk, cw))
                cur_w += add_w
        if cur_row:
            rows.append((cur_row, cur_w))

        place_above = bool(by_angle[270]) and not top_bank_occupied
        row_step = 135
        for row_idx, (row_items, total_w) in enumerate(rows):
            if place_above:
                row_bot_y = up(body[3]) + 40 + row_idx * row_step
                row_top_y = row_bot_y + 60
            else:
                base_top = (-up(-body[1]) - 95) if not by_angle[270] else (-up(-body[1]) - 135)
                row_top_y = base_top - row_idx * row_step
                row_bot_y = row_top_y - 60
                bank_y_bot = min(bank_y_bot, row_bot_y - 45)
            cur_x = tick(-total_w / 2)
            for sup_n, ret_n, chunk, cw in row_items:
                end_x = d.parallel_bank(
                    chunk, sup_n, ret_n, cur_x, tick((row_top_y + row_bot_y) / 2), cap_pitch, row_top_y, row_bot_y
                )
                center_x = tick((cur_x + end_x) / 2)
                d.flag(sup_n, (center_x, row_top_y), 90, 10)
                d.flag(ret_n, (center_x, row_bot_y), 270, 10)
                placed_bank_caps.update(chunk)
                cur_x = tick(end_x + domain_gap)

    # Group remaining horizontal rail pins into contiguous clusters so rail buses NEVER cross non-rail pins.
    # Track y-intervals of upward/downward rail flags per side so local passive wires route cleanly around them.
    side_flag_y_bands = {0: [], 180: []}
    if primary_domain and top_bank_occupied:
        for b_ang, b_band in top_bank_y_bands.items():
            side_flag_y_bands[b_ang].append(b_band)
    side_top_ret_rail = {}  # (angle, ret_net) -> (x_rail, top_y, pin)
    rail_pin_set = {p for ps in rail_pins.values() for p in ps}
    for angle in (0, 180):
        s = 1 if angle == 0 else -1
        # Partition into contiguous runs interrupted by any non-rail pin (including passive-attached signal pins).
        clusters = []
        cur = []
        for p in sorted(by_angle[angle], key=lambda k: -d.pos(k)[1]):
            if p not in top_bank_pins and p not in passive_by_pin and d.net(p) in rails:
                cur.append(p)
            else:
                if cur:
                    clusters.append(cur)
                    cur = []
        if cur:
            clusters.append(cur)

        # Compute min/max pin Y on this side to know whether top/bottom edge stubs are completely clear.
        all_side_ys = [d.pos(p)[1] for p in by_angle[angle]]
        min_side_y = min(all_side_ys) if all_side_ys else 0
        max_side_y = max(all_side_ys) if all_side_ys else 0
        side_cursor = used_sides[angle] + s * 20

        def _safe_stem(py_ref, is_ret_flag):
            st = 15
            others = [oy for oy in all_side_ys if oy != py_ref]
            while any(abs((py_ref - st if is_ret_flag else py_ref + st) - oy) < 1 for oy in others):
                st += 5
            return st

        for cl in clusters:
            by_net = defaultdict(list)
            for p in cl:
                by_net[d.net(p)].append(p)
            # Cleanest 2-pin complementary supply+return pair: orient UP/DOWN flags with minimal/zero crossings.
            sup_nets = [n for n in by_net if n not in returns]
            ret_nets = [n for n in by_net if n in returns]
            if len(cl) == 2 and len(sup_nets) == 1 and len(ret_nets) == 1:
                p_sup = by_net[sup_nets[0]][0]
                p_ret = by_net[ret_nets[0]][0]
                nsup, nret = sup_nets[0], ret_nets[0]
                ysup, yret = d.pos(p_sup)[1], d.pos(p_ret)[1]
                px_s, py_s = d.pos(p_sup)
                px_r, py_r = d.pos(p_ret)
                # Bottom-most edge cluster with supply above return (e.g. VBUS above GND at bottom of USB-C):
                # drop GND right off the pin (15u) and tuck VBUS flag compactly inside the local pocket when no
                # plain labeled signal stubs sit immediately above it.
                if ysup > yret and yret == min_side_y:
                    plain_above = [y for y in side_long_stub_ys[angle] if py_s < y <= py_s + 45]
                    if not plain_above:
                        x_ret_local = tick(px_r + s * 15)
                        d.path(p_ret, (x_ret_local, py_r), net=nret)
                        d.flag(nret, (x_ret_local, py_r), 270, 15)
                        x_sup_local = tick(px_s + s * 55)
                        above_pin_ys = [y for y in all_side_ys if py_s < y <= py_s + 20]
                        stem_len = 25 if above_pin_ys else 15
                        d.path(p_sup, (x_sup_local, py_s), net=nsup)
                        d.flag(nsup, (x_sup_local, py_s), 90, stem_len)
                        continue
                # Top-most edge cluster with return above supply (e.g. GND above VBUS at top of USB-C):
                # when an opposite-side return rail exists (e.g. shield/EH pins), bridge GND cleanly over top
                # and point VBUS straight UP in the open space above non-rail pins.
                if yret > ysup and yret == max_side_y:
                    opp_rail = side_top_ret_rail.get((180 - angle, nret))
                    if opp_rail:
                        x_ret_local = tick(px_r + s * 15)
                        top_clear_y = up(body[3]) + 20
                        opp_x, opp_y, opp_pin = opp_rail
                        d.path(p_ret, (x_ret_local, py_r), (x_ret_local, top_clear_y), (opp_x, top_clear_y), (opp_x, opp_y), net=nret)
                        d.require(p_ret, opp_pin)
                        x_sup_local = tick(px_s + s * 65)
                        d.path(p_sup, (x_sup_local, py_s), net=nsup)
                        d.flag(nsup, (x_sup_local, py_s), 90, 15)
                        continue
                x_inner = used_sides[angle] + s * 20
                if ysup > yret:
                    # Supply is above return: straight stubs outward, UP & DOWN -> 0 crossings.
                    for p_cur, net_cur, fdir in ((p_sup, nsup, 90), (p_ret, nret, 270)):
                        px, py = d.pos(p_cur)
                        tip = (x_inner, py)
                        st = _safe_stem(py, fdir == 270)
                        d.path(p_cur, tip, net=net_cur)
                        d.flag(net_cur, tip, fdir, st)
                        side_flag_y_bands[angle].append((py - (st + 25), py + 22) if fdir == 270 else (py - 5, py + st + 25))
                    side_cursor = x_inner + s * 25 if abs(x_inner + s * 25) > abs(side_cursor) else side_cursor
                    continue
                if min(ysup, yret) == min_side_y:
                    # Bottom-most cluster with return on top: jog supply slightly lower so 0 crossings occur.
                    x_ret = used_sides[angle] + s * 20
                    x_sup = x_ret + s * 35
                    px_r, py_r = d.pos(p_ret)
                    st_r = _safe_stem(py_r, True)
                    d.path(p_ret, (x_ret, py_r), net=nret)
                    d.flag(nret, (x_ret, py_r), 270, st_r)
                    px_s, py_s = d.pos(p_sup)
                    jog_x = px_s + s * 15
                    jog_y = py_s - 35
                    d.path(p_sup, (jog_x, py_s), (jog_x, jog_y), (x_sup, jog_y), net=nsup)
                    d.flag(nsup, (x_sup, jog_y), 90, 15)
                    side_flag_y_bands[angle].append((jog_y - 10, py_r + 10))
                    side_cursor = x_sup + s * 25 if abs(x_sup + s * 25) > abs(side_cursor) else side_cursor
                    continue
                # Middle sandwiched cluster with return above supply (e.g. VSSA above VDDA, VSS_1 above VDD_1):
                # keep strict vertical polarity: return DOWN at x_ret, supply UP at x_sup (clean 90° crossing).
                x_ret = used_sides[angle] + s * 20
                x_sup = x_ret + s * 30
                px_r, py_r = d.pos(p_ret)
                st_r = _safe_stem(py_r, True)
                d.path(p_ret, (x_ret, py_r), net=nret)
                d.flag(nret, (x_ret, py_r), 270, st_r)
                px_s, py_s = d.pos(p_sup)
                st_s = _safe_stem(py_s, False)
                d.path(p_sup, (x_sup, py_s), net=nsup)
                d.flag(nsup, (x_sup, py_s), 90, st_s)
                side_flag_y_bands[angle].append((py_r - (st_r + 25), py_s + st_s + 25))
                side_cursor = x_sup + s * 25 if abs(x_sup + s * 25) > abs(side_cursor) else side_cursor
                continue

            # General contiguous cluster: short vertical rails per net with strict UP (supply) / DOWN (return) flags.
            x_run = used_sides[angle] + s * 20
            for net_cur, net_pins in sorted(by_net.items()):
                is_ret = net_cur in returns
                if len(net_pins) == 1:
                    p_cur = net_pins[0]
                    px, py = d.pos(p_cur)
                    fdir = 270 if is_ret else 90
                    stem_len = _safe_stem(py, is_ret)
                    band_lo = py - (stem_len + 25 if is_ret else 5)
                    band_hi = py + (5 if is_ret else stem_len + 25)
                    if any(not (band_hi < lo or band_lo > hi) for lo, hi in side_flag_y_bands[angle]):
                        x_run += s * 30
                    d.path(p_cur, (x_run, py), net=net_cur)
                    d.flag(net_cur, (x_run, py), fdir, stem_len)
                    side_flag_y_bands[angle].append((band_lo, band_hi))
                else:
                    d.shared_rail(net_pins, "y", x_run, net=net_cur)
                    d.require(*net_pins)
                    fy = min(d.pos(k)[1] for k in net_pins) if is_ret else max(d.pos(k)[1] for k in net_pins)
                    st_m = _safe_stem(fy, is_ret)
                    d.flag(net_cur, (x_run, fy), 270 if is_ret else 90, st_m)
                    if is_ret:
                        top_p = max(net_pins, key=lambda k: d.pos(k)[1])
                        side_top_ret_rail[(angle, net_cur)] = (x_run, d.pos(top_p)[1], top_p)
                    lo_y = min(d.pos(k)[1] for k in net_pins)
                    hi_y = max(d.pos(k)[1] for k in net_pins)
                    side_flag_y_bands[angle].append((lo_y - (40 if is_ret else 5), hi_y + (5 if is_ret else 40)))
                x_run += s * 25
            if abs(x_run) > abs(side_cursor):
                side_cursor = x_run

        used_sides[angle] = side_cursor

    # Handle vertical 90/270 rail pins if present on symbol.
    for (angle, net), pins in sorted(rail_pins.items()):
        if angle in (90, 270):
            bus_y = up(body[3]) + 25 if angle == 90 else -up(-body[1]) - 25
            d.shared_rail(pins, "x", bus_y, net=net)
            d.require(*pins)
            d.flag(net, (min(d.pos(p)[0] for p in pins), bus_y), angle, 15)

    # Record valid same-rail separate local islands across distinct chip sides/clusters/pin-attached peripherals.
    local_rail_flags = (
        set(returns)
        | {n for _, n in rail_pins}
        | {n for dom in domain_caps for n in dom}
        | {d.other(r, net) for items in passive_by_pin.values() for r, net in items if d.other(r, net) in rails}
    )
    for net in sorted(local_rail_flags):
        if net in {n for _, n in rail_pins} or owned_by_pin or shared_caps or passive_by_pin or crystal_tanks or unattached_passives:
            d.island(net, "大型芯片多侧供电与回流引脚分别就近引出，避免长线跨穿符号本体")

    # Place crystal resonator tanks neatly on their MCU pin sides (supports 2-pin and 4-pin SMD crystals).
    passive_pin_ys = {angle: [d.pos(k)[1] for k in by_angle[angle] if k in passive_by_pin] for angle in (0, 180)}
    for tank in crystal_tanks:
        p0, p1 = tank["pins"]
        if d.pos(p0)[1] >= d.pos(p1)[1]:
            p_hi, p_lo = p0, p1
            n_hi, n_lo = tank["nets"][0], tank["nets"][1]
        else:
            p_hi, p_lo = p1, p0
            n_hi, n_lo = tank["nets"][1], tank["nets"][0]
        angle = d.direction(p_hi)
        s = 1 if angle == 0 else -1
        y_role = tank["crystal"]

        # Choose rotation placing n_hi strictly above n_lo so wires never cross.
        t_hi = d.terminal(y_role, n_hi)
        t_lo = d.terminal(y_role, n_lo)
        best_rot = max(
            (0, 90, 180, 270),
            key=lambda rt: (
                d.mapped(t_hi, rt)[1] - d.mapped(t_lo, rt)[1],
                -s * d.mapped(t_hi, rt)[0],
            ),
        )
        trunk_in = used_sides[angle] + s * 20
        xtal_x = used_sides[angle] + s * 75
        px_hi, py_hi = d.pos(p_hi)
        px_lo, py_lo = d.pos(p_lo)
        xtal_y = tick((py_hi + py_lo) / 2)
        # If passive pins sit immediately below crystal, shift crystal cluster slightly UP so lower lines stay clear.
        low_passive_ys = [y for y in passive_pin_ys.get(angle, []) if y < py_lo]
        if low_passive_ys:
            max_below = max(low_passive_ys)
            bot_dy = min(d.mapped(t_lo, best_rot)[1], 0)
            needed_cy = tick(max_below + 65 + abs(bot_dy))
            if needed_cy > xtal_y:
                xtal_y = needed_cy
        d.put(y_role, xtal_x, xtal_y, best_rot)

        xh, yh = d.pos(t_hi)
        xl, yl = d.pos(t_lo)
        dir_hi = d.direction(t_hi)
        dir_lo = d.direction(t_lo)
        bus_y_hi = max(yh + (15 if dir_hi == 90 else 0), py_hi)
        # Keep lower crystal bus up with shifted crystal when passive pins sit below p_lo.
        shifted_up = bool(low_passive_ys and xtal_y > tick((py_hi + py_lo) / 2))
        bus_y_lo = (yl - (15 if dir_lo == 270 else 0)) if shifted_up else min(yl - (15 if dir_lo == 270 else 0), py_lo)

        # Wire MCU pins out to crystal terminals cleanly without touching neighboring crystal pins.
        def _wire_xtal_leg(p_core, py_core, t_xtal, x_xtal, y_xtal, dir_xtal, bus_y, net_x, trunk_x):
            if net_x.startswith("$"):
                wired_anon_nets.add(net_x)
            tip_x = x_xtal + (15 if dir_xtal == 0 else (-15 if dir_xtal == 180 else 0))
            pts = [p_core, (trunk_x, py_core)]
            if bus_y != py_core:
                pts.append((trunk_x, bus_y))
            pts.append((tip_x, bus_y))
            if tip_x != x_xtal or bus_y != y_xtal:
                pts.append((tip_x, y_xtal))
            pts.append(t_xtal)
            # Remove consecutive duplicate vertices before emitting path.
            clean = [pts[0]]
            for pt in pts[1:]:
                if pt != clean[-1]:
                    clean.append(pt)
            d.path(*clean, net=net_x)
            return bus_y, tip_x

        _wire_xtal_leg(p_hi, py_hi, t_hi, xh, yh, dir_hi, bus_y_hi, n_hi, trunk_in)
        _wire_xtal_leg(p_lo, py_lo, t_lo, xl, yl, dir_lo, bus_y_lo, n_lo, trunk_in + s * 10)

        # Handle 4-pin SMD crystal ground pins cleanly along their pin directions as single continuous stubs.
        for gpin in d.pinmap[y_role]:
            if d.net(gpin) in returns:
                gdir = d.direction(gpin)
                step_len = 25 if gdir in (90, 270) else 20
                d.flag(d.net(gpin), gpin, gdir, step_len)

        # Place feedback resistor (if present) vertically right next to crystal between bus_y_hi and bus_y_lo.
        next_out_x = xtal_x + s * 40
        for r_fb in tank["fb"]:
            rot_fb = d.orient(r_fb, n_hi, 90)
            d.put(r_fb, next_out_x, tick((bus_y_hi + bus_y_lo) / 2), rot_fb)
            d.path((xh, bus_y_hi), (next_out_x, bus_y_hi), d.terminal(r_fb, n_hi), net=n_hi)
            d.path((xl, bus_y_lo), (next_out_x, bus_y_lo), d.terminal(r_fb, n_lo), net=n_lo)
            next_out_x += s * 35

        # Place matched load capacitors symmetrically outside crystal and join GND cleanly.
        cap_col_x = next_out_x + s * 25
        cap_gnd_x = cap_col_x + s * 55
        gnd_taps = []
        for net_x, t_xtal, y_bus, p_core in ((n_hi, t_hi, bus_y_hi, p_hi), (n_lo, t_lo, bus_y_lo, p_lo)):
            cap_r = tank["caps"].get(net_x)
            if not cap_r:
                d.require(p_core, t_xtal)
                continue
            rot_c = d.orient(cap_r, net_x, 180 if s > 0 else 0)
            pin_dx, _, _ = d.mapped(d.terminal(cap_r, net_x), rot_c)
            d.put(cap_r, tick(cap_col_x - pin_dx), y_bus, rot_c)
            t_in = d.terminal(cap_r, net_x)
            ret_net = d.other(cap_r, net_x)
            t_gnd = d.terminal(cap_r, ret_net)
            d.path((xh if net_x == n_hi else xl, y_bus), t_in, net=net_x)
            d.require(p_core, t_xtal, t_in)
            d.path(t_gnd, (cap_gnd_x, y_bus), net=ret_net)
            gnd_taps.append((cap_gnd_x, y_bus, ret_net))

        if len(gnd_taps) == 2:
            d.path((cap_gnd_x, gnd_taps[0][1]), (cap_gnd_x, gnd_taps[1][1]), net=gnd_taps[0][2])
            d.flag(gnd_taps[0][2], (cap_gnd_x, min(gnd_taps[0][1], gnd_taps[1][1])), 270, 15)
        elif len(gnd_taps) == 1:
            d.flag(gnd_taps[0][2], (cap_gnd_x, gnd_taps[0][1]), 270, 15)

        used_sides[angle] = cap_gnd_x + s * 25
        # Reserve crystal Y-span strictly at its actual bus level so lower NRST/passive pins run straight below without jogging.
        side_flag_y_bands[angle].append((bus_y_lo - 10, bus_y_hi + 25))

    # Place local passives attached to horizontal (0/180) pins cleanly outside crystal/rail layers.
    placed_side_passives = set()
    for angle in (0, 180):
        s = 1 if angle == 0 else -1
        side_pins = [p for p in sorted(by_angle[angle], key=lambda k: -d.pos(k)[1]) if p in passive_by_pin]
        if not side_pins:
            continue
        flag_bands = list(side_flag_y_bands[angle])
        for _, b_ang, pa, pb in bridge_terms:
            if b_ang == angle:
                y_a, y_b = d.pos(pa)[1], d.pos(pb)[1]
                flag_bands.append((min(y_a, y_b) - 10, max(y_a, y_b) + 10))
        for lad in diff_ladders:
            if lad["angle"] == angle:
                y_a, y_b = d.pos(lad["p_hi"])[1], d.pos(lad["p_lo"])[1]
                flag_bands.append((min(y_a, y_b) - 55, max(y_a, y_b) + 55))
        all_straight_single = (
            all(
                len(passive_by_pin[p]) == 1
                and not tail_chain.get(passive_by_pin[p][0][0])
                and not any(lo <= d.pos(p)[1] <= hi for lo, hi in flag_bands)
                for p in side_pins
            )
            and all(
                d.pos(side_pins[i])[1] - d.pos(side_pins[i + 1])[1] >= 45
                for i in range(len(side_pins) - 1)
            )
        )
        base_trunk_x = used_sides[angle] + s * 15
        col_x = (used_sides[angle] + s * 35) if all_straight_single else (base_trunk_x + s * (10 * len(side_pins) + 30))
        used_sides[angle] = col_x + s * 55
        next_y = None
        prev_flag_down = False
        occupied_pin_ys = {d.pos(k)[1] for k in by_angle[angle]}
        used_route_ys = set()
        angle_ret_taps = defaultdict(list)
        angle_sup_taps = defaultdict(list)
        angle_other_ys = []
        angle_out_flag_x = col_x + s * 40
        for p_idx, p in enumerate(side_pins):
            px, py = d.pos(p)
            # side_pins is sorted top-to-bottom while passive clusters stack downward:
            # assign outer-to-inner channels from top to bottom so downward L-bends nest with 0 crossings.
            ch_idx = len(side_pins) - 1 - p_idx
            trunk_x = (col_x - s * 20) if all_straight_single else (base_trunk_x + s * (10 * ch_idx))
            # If horizontal pin line at py would hit a rail/crystal band, jog to the nearest clear unoccupied Y.
            entry_x = px + s * (35 + 10 * ch_idx)
            other_ys = (occupied_pin_ys - {py}) | used_route_ys

            def _clear_y(cy):
                return cy not in other_ys and not any(lo <= cy <= hi for lo, hi in flag_bands)

            wire_y = py
            if not _clear_y(wire_y):
                # Upper-half pins search upward first so they never dive across lower-half pins.
                down_cands = [py - step for step in range(10, 220, 10)]
                up_cands = [py + step for step in range(10, 220, 10)]
                mid_y = (min(occupied_pin_ys) + max(occupied_pin_ys)) / 2 if occupied_pin_ys else 0
                cands = (up_cands + down_cands) if py > mid_y else (down_cands + up_cands)
                wire_y = next(
                    (tick(cy) for cy in cands if _clear_y(tick(cy))),
                    py,
                )
            used_route_ys.add(wire_y)
            items = sorted(
                passive_by_pin[p],
                key=lambda item: (
                    0 if d.other(item[0], item[1]) in (rails - returns)
                    else (2 if d.other(item[0], item[1]) in returns else 1),
                    item[0],
                ),
            )
            cluster_top = wire_y if next_y is None else min(wire_y, next_y)
            placed_terms = []
            inner_target_x = col_x - s * 20
            out_flag_x = col_x + s * 40
            shared_ret_y = {}
            ret_counts = defaultdict(int)
            for rr, nn in items:
                if not tail_chain.get(rr):
                    on = d.other(rr, nn)
                    if on in returns:
                        ret_counts[on] += 1
            ret_seen = defaultdict(int)
            # Dedicated vertical decoupling bank for supply-pin-owned capacitors (Power UP -> Vertical Caps -> GND DOWN).
            p_net = d.net(p)
            is_vert_decouple = (
                p_net in rails
                and p_net not in returns
                and bool(items)
                and all(
                    d.card_kind(rr) == "capacitor"
                    and not tail_chain.get(rr)
                    and d.other(rr, nn) in returns
                    for rr, nn in items
                )
            )
            if is_vert_decouple:
                cap_refs = [rr for rr, _ in items]
                ret_n = d.other(cap_refs[0], p_net)
                cap_pitch_s = 55
                b_top = tick(wire_y if next_y is None else min(wire_y, next_y - 20))
                b_bot = tick(b_top - 60)
                next_y = b_bot - 45
                x_left = col_x if s > 0 else (col_x - (len(cap_refs) - 1) * cap_pitch_s)
                end_x = d.parallel_bank(
                    cap_refs, p_net, ret_n, x_left, tick((b_top + b_bot) / 2), cap_pitch_s, b_top, b_bot
                )
                inner_cx = x_left if s > 0 else end_x
                outer_cx = end_x if s > 0 else x_left
                pts = [p]
                if wire_y != py:
                    pts.extend([(entry_x, py), (entry_x, wire_y)])
                if b_top != wire_y:
                    pts.extend([(trunk_x, wire_y), (trunk_x, b_top)])
                pts.append((inner_cx, b_top))
                d.path(*pts, net=p_net)
                d.flag(p_net, (inner_cx, b_top), 90, 15)
                d.flag(ret_n, (outer_cx, b_bot), 270, 15)
                d.require(p, *[d.terminal(rr, p_net) for rr in cap_refs])
                if len(cap_refs) > 1:
                    d.require(*[d.terminal(rr, ret_n) for rr in cap_refs])
                placed_side_passives.update(cap_refs)
                far_x = outer_cx + s * 35
                used_sides[angle] = max(used_sides[angle], far_x) if s > 0 else min(used_sides[angle], far_x)
                continue

            for idx, (r, net) in enumerate(items):
                steps = tail_chain.get(r, [])
                cur_tail = d.other(r, net) if not steps else None
                for q_s, m_s in steps:
                    cur_tail = d.other(q_s, m_s)
                if cur_tail in (rails - returns) and prev_flag_down and (idx == 0 or steps):
                    cluster_top -= 45
                step_h = 55 if (steps or d.card_kind(r) == "diode") else 30
                ry = tick(cluster_top - idx * step_h)
                next_y = ry - step_h
                prev_flag_down = False
                rot_r = d.orient(r, net, 180 if s > 0 else 0)
                t_in = d.terminal(r, net)
                pin_dx, _, _ = d.mapped(t_in, rot_r)
                cx_r = tick(inner_target_x - pin_dx)
                d.put(r, cx_r, ry, rot_r)
                placed_side_passives.add(r)
                t_in = d.terminal(r, net)
                placed_terms.append(t_in)
                if net.startswith("$"):
                    wired_anon_nets.add(net)
                if idx == 0:
                    pts = [p]
                    if wire_y != py:
                        pts.extend([(entry_x, py), (entry_x, wire_y)])
                    pts.append((trunk_x, wire_y))
                    if ry != wire_y:
                        pts.append((trunk_x, ry))
                    pts.append(t_in)
                    is_if_net = (not net.startswith("$")) and (net in d.spec["intent"].get("interfaces", ()))
                    if is_if_net and len(pts) > 2:
                        d.path(pts[0], pts[1], net=net, label=True)
                        d.path(*pts[1:], net=net)
                    else:
                        d.path(*pts, net=net, label=is_if_net)
                    if net in rails:
                        fdir = 270 if net in returns else 90
                        flag_pt = (trunk_x, wire_y)
                        if (
                            fdir == 90
                            and ry <= wire_y - 30
                            and any(y > wire_y for y in occupied_pin_ys)
                            and abs(d.pos(t_in)[0] - trunk_x) >= 30
                        ):
                            # Tap upright supply flag on the dropped horizontal branch so it never crosses upper signal pins.
                            flag_pt = (tick((trunk_x + d.pos(t_in)[0]) / 2), ry)
                        if abs(flag_pt[0] - d.pos(t_in)[0]) < 1 and abs(flag_pt[1] - d.pos(t_in)[1]) < 1:
                            # Step 15u back along the horizontal wire so the vertical flag stem never lands perpendicularly on t_in.
                            flag_pt = (tick(flag_pt[0] - s * 15), flag_pt[1])
                        d.flag(net, flag_pt, fdir, 15)
                    for sib in core_pins_by_net.get(net, []):
                        if sib != p and sib in passive_sibling_pins:
                            spx, spy = d.pos(sib)
                            t_in_x = d.pos(t_in)[0]
                            sib_x = tick(trunk_x - s * 15) if (abs(trunk_x - t_in_x) < 1 and abs(trunk_x - spx) >= 25) else trunk_x
                            d.path(sib, (sib_x, spy), (sib_x, wire_y), net=net)
                            d.require(p, sib)
                else:
                    d.path((trunk_x, wire_y), (trunk_x, ry), t_in, net=net)

                cur_r = r
                cur_net = d.other(r, net)
                cur_term = d.terminal(r, cur_net)
                for q, mid_net in steps:
                    wired_anon_nets.add(mid_net)
                    rot_q = d.orient(q, mid_net, 180 if s > 0 else 0)
                    q_in = d.terminal(q, mid_net)
                    q_dx, _, _ = d.mapped(q_in, rot_q)
                    cx_q = tick(d.pos(cur_term)[0] + s * 35 - q_dx)
                    d.put(q, cx_q, ry, rot_q)
                    placed_side_passives.add(q)
                    q_in_pos = d.terminal(q, mid_net)
                    d.path(cur_term, q_in_pos, net=mid_net)
                    d.require(cur_term, q_in_pos)
                    cur_r = q
                    cur_net = d.other(q, mid_net)
                    cur_term = d.terminal(q, cur_net)
                    used_sides[angle] = max(used_sides[angle], cx_q + 50) if s > 0 else min(used_sides[angle], cx_q - 50)

                other_net = cur_net
                t_out = cur_term
                out_dir = d.direction(t_out)
                term_flag_x = tick(d.pos(t_out)[0] + s * 20) if steps else out_flag_x
                if other_net in rails:
                    if not steps and other_net in returns:
                        d.path(t_out, (angle_out_flag_x, ry), net=other_net)
                        angle_ret_taps[other_net].append((ry, t_out))
                        prev_flag_down = True
                        continue
                    if not steps and other_net not in returns:
                        d.path(t_out, (angle_out_flag_x, ry), net=other_net)
                        angle_sup_taps[other_net].append((ry, t_out, out_dir, idx))
                        continue
                    angle_other_ys.append(ry)
                    flag_ang = 270 if other_net in returns else 90
                    if flag_ang == 270:
                        prev_flag_down = True
                    d.path(t_out, (term_flag_x, ry), net=other_net)
                    d.flag(other_net, (term_flag_x, ry), flag_ang, 15)
                elif not other_net.startswith("$"):
                    angle_other_ys.append(ry)
                    w_len = max(50, up(_textwidth(other_net) + 30))
                    d.path(t_out, move(d.pos(t_out), out_dir, w_len), net=other_net, label=True)
            if placed_terms:
                d.require(p, *placed_terms)
        # Join simple return-terminated passives on this side onto ONE clean vertical return bus per return
        # domain, and symmetrically join simple supply-terminated pull-ups onto ONE clean vertical supply bus
        # per supply rail whenever no other net's horizontal tap crosses their vertical span.
        all_ret_ys = {rn: [ry_t for ry_t, _ in ts] for rn, ts in angle_ret_taps.items()}
        all_sup_ys = {sn: [ry_t for ry_t, _, _, _ in ts] for sn, ts in angle_sup_taps.items()}
        for ret_net, taps in sorted(angle_ret_taps.items()):
            taps_sorted = sorted(taps, key=lambda item: -item[0])
            top_y, bot_y = taps_sorted[0][0], taps_sorted[-1][0]
            blockers = (
                list(angle_other_ys)
                + [y for sn, ys in all_sup_ys.items() for y in ys]
                + [y for rn, ys in all_ret_ys.items() if rn != ret_net for y in ys]
            )
            blocked = any(bot_y <= oy <= top_y for oy in blockers)
            if len(taps_sorted) >= 2 and not blocked:
                d.path((angle_out_flag_x, top_y), (angle_out_flag_x, bot_y), net=ret_net)
                d.require(*[t for _, t in taps_sorted])
                d.flag(ret_net, (angle_out_flag_x, bot_y), 270, 15)
            else:
                for ry_t, _ in taps_sorted:
                    d.flag(ret_net, (angle_out_flag_x, ry_t), 270, 15)
        for sup_net, taps in sorted(angle_sup_taps.items()):
            taps_sorted = sorted(taps, key=lambda item: -item[0])
            top_y, bot_y = taps_sorted[0][0], taps_sorted[-1][0]
            blockers = (
                list(angle_other_ys)
                + [y for rn, ys in all_ret_ys.items() for y in ys]
                + [y for sn, ys in all_sup_ys.items() if sn != sup_net for y in ys]
            )
            blocked = any(bot_y <= oy <= top_y for oy in blockers)
            if len(taps_sorted) >= 2 and not blocked:
                d.path((angle_out_flag_x, top_y), (angle_out_flag_x, bot_y), net=sup_net)
                d.require(*[t for _, t, _, _ in taps_sorted])
                d.flag(sup_net, (angle_out_flag_x, top_y), 90, 15)
            else:
                for ry_t, _, _out_dir_t, _idx_t in taps_sorted:
                    d.flag(sup_net, (angle_out_flag_x, ry_t), 90, 15)

    # Ensure any passive tied to 90/270 pins gets placed cleanly too.
    for p, items in passive_by_pin.items():
        for r, _ in items:
            if r not in placed_side_passives and r not in unattached_passives:
                unattached_passives.append(r)

    # Place differential/bridge termination passives neatly outside side stubs without splitting labels.
    for r, angle, pa, pb in bridge_terms:
        s = 1 if angle == 0 else -1
        (p_hi, (_, y_hi)), (p_lo, (_, y_lo)) = sorted(
            [(pa, d.pos(pa)), (pb, d.pos(pb))], key=lambda item: -item[1][1]
        )
        n_hi, n_lo = d.net(p_hi), d.net(p_lo)
        stub_len = max(45, up(_textwidth(n_hi) + 24), up(_textwidth(n_lo) + 24))
        rx = tick(used_sides[angle] + s * 35)
        rot_r = d.orient(r, n_lo, 90)
        t_hi, t_lo = d.terminal(r, n_hi), d.terminal(r, n_lo)
        _, dy_hi, _ = d.mapped(t_hi, rot_r)
        _, dy_lo, _ = d.mapped(t_lo, rot_r)
        if abs(y_hi - y_lo) >= abs(dy_lo - dy_hi):
            r_cy = tick((y_hi + y_lo) / 2)
            rot_r = d.orient(r, n_hi, 90)
            t_hi, t_lo = d.terminal(r, n_hi), d.terminal(r, n_lo)
            d.put(r, rx, r_cy, rot_r)
            in_hi = move(d.pos(t_hi), d.direction(t_hi), 15)
            in_lo = move(d.pos(t_lo), d.direction(t_lo), 15)
            tap_outer = rx + s * 20
            label_x = tap_outer + s * stub_len
            d.path(p_hi, (rx, y_hi), (label_x, y_hi), net=n_hi, label=True)
            d.path((rx, y_hi), (rx, in_hi[1]), t_hi, net=n_hi) if y_hi > d.pos(t_hi)[1] else d.path((tap_outer, y_hi), (tap_outer, in_hi[1]), in_hi, t_hi, net=n_hi)
            d.path(p_lo, (rx, y_lo), (label_x, y_lo), net=n_lo, label=True)
            d.path((rx, y_lo), (rx, in_lo[1]), t_lo, net=n_lo) if y_lo < d.pos(t_lo)[1] else d.path((tap_outer, y_lo), (tap_outer, in_lo[1]), in_lo, t_lo, net=n_lo)
        else:
            r_cy = tick(y_hi + 40)
            d.put(r, rx, r_cy, rot_r)
            in_lo = move(d.pos(t_lo), d.direction(t_lo), 15)
            tap_outer = rx + s * 20
            label_x = tap_outer + s * stub_len
            d.path(p_hi, (rx, y_hi), (label_x, y_hi), net=n_hi, label=True)
            d.path((rx, y_hi), t_hi, net=n_hi)
            d.path(p_lo, (tap_outer, y_lo), (label_x, y_lo), net=n_lo, label=True)
            d.path((tap_outer, y_lo), (tap_outer, in_lo[1]), in_lo, t_lo, net=n_lo)
        d.require(p_hi, t_hi)
        d.require(p_lo, t_lo)
        used_sides[angle] = label_x + s * 15

    # Place full two-wire differential ladders (bias pull-up/down + cross termination + optional TVS/ESD).
    for lad in diff_ladders:
        angle = lad["angle"]
        s = 1 if angle == 0 else -1
        p_hi, p_lo = lad["p_hi"], lad["p_lo"]
        n_hi, n_lo = lad["n_hi"], lad["n_lo"]
        y_hi, y_lo = d.pos(p_hi)[1], d.pos(p_lo)[1]
        # If upper pin has pull-down (return) bias and/or lower pin has pull-up (supply) bias,
        # cleanly swap the two rails at step_x so pull-up sits on the upper rail (flag UP) and
        # pull-down sits on the lower rail (flag DOWN) without colliding inside the gap.
        hi_has_ret = any(d.other(r, n_hi) in returns for r in lad["bias_hi"])
        lo_has_sup = any(d.other(r, n_lo) not in returns for r in lad["bias_lo"])
        swap_rails = (hi_has_ret and not any(d.other(r, n_hi) not in returns for r in lad["bias_hi"])) or (
            lo_has_sup and not any(d.other(r, n_lo) in returns for r in lad["bias_lo"])
        )
        if swap_rails:
            p_top, n_top, y_top, bias_top = p_lo, n_lo, y_lo, lad["bias_lo"]
            p_bot, n_bot, y_bot, bias_bot = p_hi, n_hi, y_hi, lad["bias_hi"]
        else:
            p_top, n_top, y_top, bias_top = p_hi, n_hi, y_hi, lad["bias_hi"]
            p_bot, n_bot, y_bot, bias_bot = p_lo, n_lo, y_lo, lad["bias_lo"]

        if y_hi - y_lo >= 70:
            rail_y_hi, rail_y_lo = y_hi, y_lo
        else:
            mid_y = tick((y_hi + y_lo) / 2)
            rail_y_hi = tick(mid_y + 40)
            rail_y_lo = tick(mid_y - 40)
        step_x = tick(used_sides[angle] + s * 15)
        x_cur = tick(step_x + s * 15) if swap_rails else step_x

        # 1. Optional pull-up / pull-down bias resistors on upper/lower differential rails.
        if bias_top or bias_bot:
            x_bias = tick(x_cur + s * 30)
            for idx_b, r in enumerate(bias_top):
                bx = tick(x_bias + s * idx_b * 35)
                rail = d.other(r, n_top)
                is_ret = rail in returns
                rot_r = d.orient(r, n_top, 270)
                t_sig = d.terminal(r, n_top)
                _, dy_sig, _ = d.mapped(t_sig, rot_r)
                ry = tick(rail_y_hi + 20 - dy_sig)
                d.put(r, bx, ry, rot_r)
                t_sig = d.terminal(r, n_top)
                t_rail = d.terminal(r, rail)
                d.path((bx, rail_y_hi), t_sig, net=n_top)
                d.flag(rail, t_rail, angle if is_ret else 90, 15)
                d.require(p_top, t_sig)
            for idx_b, r in enumerate(bias_bot):
                bx = tick(x_bias + s * idx_b * 35)
                rail = d.other(r, n_bot)
                is_ret = rail in returns
                rot_r = d.orient(r, n_bot, 90)
                t_sig = d.terminal(r, n_bot)
                _, dy_sig, _ = d.mapped(t_sig, rot_r)
                ry = tick(rail_y_lo - 20 - dy_sig)
                d.put(r, bx, ry, rot_r)
                t_sig = d.terminal(r, n_bot)
                t_rail = d.terminal(r, rail)
                d.path((bx, rail_y_lo), t_sig, net=n_bot)
                d.flag(rail, t_rail, 270 if is_ret else angle, 15)
                d.require(p_bot, t_sig)
            max_b = max(len(bias_top), len(bias_bot))
            x_cur = tick(x_bias + s * (35 * (max_b - 1) + 45))

        # 2. Optional vertical cross-termination resistor(s) (e.g. 120R) between rail_y_hi and rail_y_lo.
        for r in lad["cross"]:
            x_term = tick(x_cur + s * 25)
            rot_r = d.orient(r, n_top, 90)
            r_cy = tick((rail_y_hi + rail_y_lo) / 2)
            d.put(r, x_term, r_cy, rot_r)
            t_hi = d.terminal(r, n_top)
            t_lo = d.terminal(r, n_bot)
            d.path((x_term, rail_y_hi), t_hi, net=n_top)
            d.path((x_term, rail_y_lo), t_lo, net=n_bot)
            d.require(p_top, t_hi)
            d.require(p_bot, t_lo)
            x_cur = tick(x_term + s * 45)

        # 3. Optional 3+ pin TVS / ESD protection device(s) spanning n_top, n_bot, and rail(s).
        for r in lad["tvs"]:
            t_hi_raw = d.terminal(r, n_top)
            t_lo_raw = d.terminal(r, n_bot)
            rail_terms_raw = [q for q in d.pinmap[r] if d.net(q) in rails]
            best_rot = 0
            best_score = None
            for rot_cand in (0, 90, 180, 270):
                dx_h, dy_h, dir_h = d.mapped(t_hi_raw, rot_cand)
                dx_l, dy_l, dir_l = d.mapped(t_lo_raw, rot_cand)
                rail_dirs = [d.mapped(q, rot_cand)[2] for q in rail_terms_raw]
                inward_dir = 180 if s > 0 else 0
                score = (
                    1 if dy_h > dy_l else 0,
                    sum(1 for rd in rail_dirs if rd in (270, angle)),
                    1 if (dir_h == inward_dir and dir_l == inward_dir) else 0,
                    1 if (dir_h == 90 and dir_l == 270) else 0,
                )
                if best_score is None or score > best_score:
                    best_score = score
                    best_rot = rot_cand
            tvs_cy = tick((rail_y_hi + rail_y_lo) / 2)
            min_dx = min(d.mapped(q, best_rot)[0] for q in d.pinmap[r])
            max_dx = max(d.mapped(q, best_rot)[0] for q in d.pinmap[r])
            span_in = abs(min_dx) if s > 0 else abs(max_dx)
            span_out = abs(max_dx) if s > 0 else abs(min_dx)
            x_tvs = tick(x_cur + s * (span_in + 35))
            d.put(r, x_tvs, tvs_cy, best_rot)
            t_hi = d.terminal(r, n_top)
            t_lo = d.terminal(r, n_bot)
            hx, hy = d.pos(t_hi)
            lx, ly = d.pos(t_lo)
            h_dir, l_dir = d.direction(t_hi), d.direction(t_lo)
            if h_dir in (90, 270):
                d.path((hx, rail_y_hi), t_hi, net=n_top)
            else:
                tap_hx = tick(hx + (15 if h_dir == 0 else -15))
                d.path((tap_hx, rail_y_hi), (tap_hx, hy), t_hi, net=n_top)
            if l_dir in (90, 270):
                d.path((lx, rail_y_lo), t_lo, net=n_bot)
            else:
                tap_lx = tick(lx + (15 if l_dir == 0 else -15))
                d.path((tap_lx, rail_y_lo), (tap_lx, ly), t_lo, net=n_bot)
            for tp in rail_terms_raw:
                rn = d.net(tp)
                rdir = d.direction(tp)
                if rn in returns and rdir in (0, 180):
                    tx, ty = d.pos(tp)
                    fx = tick(tx + (15 if rdir == 0 else -15))
                    d.path(tp, (fx, ty), net=rn)
                    d.flag(rn, (fx, ty), 270, 15)
                else:
                    d.flag(rn, tp, rdir, 15)
            d.require(p_top, t_hi)
            d.require(p_bot, t_lo)
            x_cur = tick(x_tvs + s * (span_out + 40))

        # 4. Continuous horizontal differential rails from IC pins to outer clean net labels.
        stub_len = max(55, up(_textwidth(n_top) + 30), up(_textwidth(n_bot) + 30))
        label_x = tick(x_cur + s * stub_len)
        top_jog_x = tick(step_x + s * 10) if swap_rails else step_x
        if not swap_rails and rail_y_hi == y_top:
            d.path(p_top, (x_cur, rail_y_hi), net=n_top)
        else:
            d.path(p_top, (top_jog_x, y_top), (top_jog_x, rail_y_hi), (x_cur, rail_y_hi), net=n_top)
        d.path((x_cur, rail_y_hi), (label_x, rail_y_hi), net=n_top, label=True)
        if not swap_rails and rail_y_lo == y_bot:
            d.path(p_bot, (x_cur, rail_y_lo), net=n_bot)
        else:
            d.path(p_bot, (step_x, y_bot), (step_x, rail_y_lo), (x_cur, rail_y_lo), net=n_bot)
        d.path((x_cur, rail_y_lo), (label_x, rail_y_lo), net=n_bot, label=True)
        used_sides[angle] = label_x + s * 15

    # Place any remaining unattached passives, grouping 2-element series branches (e.g. LED+R
    # indicators or RC enable/control branches) and multi-element rail-tied banks onto shared
    # supply/return buses instead of repeating redundant flags on every component.
    if unattached_passives:
        rem = list(unattached_passives)
        # 1. Detect 2-element vertical series branches (r1 -- mid -- r2) within rem.
        mid_owners = defaultdict(list)
        for r in rem:
            if len(d.pinmap[r]) != 2:
                continue
            for n in d.networks(r):
                if n not in rails:
                    mid_owners[n].append(r)
        used_in_series = set()
        series_branches = []
        for mid, pair in sorted(mid_owners.items()):
            if len(pair) != 2:
                continue
            r1, r2 = pair
            if r1 in used_in_series or r2 in used_in_series:
                continue
            # Ensure midpoint is not also wired to an already-placed role in this zone.
            if any(mid in d.networks(o) for o in d.roles if o not in (r1, r2)):
                continue
            n1 = d.other(r1, mid)
            n2 = d.other(r2, mid)
            # Accept anonymous midpoints (e.g. LED+R) or named control midpoints between supply & return.
            if not mid.startswith("$") and not ((n1 in rails and n2 in returns) or (n2 in rails and n1 in returns)):
                continue
            if n1 in returns and n2 not in returns:
                top_r, top_net, bot_r, bot_net = r2, n2, r1, n1
            elif n2 in returns and n1 not in returns:
                top_r, top_net, bot_r, bot_net = r1, n1, r2, n2
            elif n2 in rails and n1 not in rails:
                top_r, top_net, bot_r, bot_net = r2, n2, r1, n1
            else:
                top_r, top_net, bot_r, bot_net = r1, n1, r2, n2
            used_in_series.update((top_r, bot_r))
            series_branches.append({
                "top_r": top_r,
                "top_net": top_net,
                "mid": mid,
                "bot_r": bot_r,
                "bot_net": bot_net,
            })
        if series_branches:
            rem = [r for r in rem if r not in used_in_series]
            # Sort so branches sharing return rail and supply rail are contiguous for bus merging.
            series_branches.sort(
                key=lambda b: (
                    0 if b["bot_net"] in returns else 1,
                    b["bot_net"],
                    0 if b["top_net"] in rails else 1,
                    b["top_net"],
                    b["top_r"],
                )
            )
            max_top_span = max(d.span(b["top_r"]) for b in series_branches)
            max_bot_span = max(d.span(b["bot_r"]) for b in series_branches)
            has_named_mid = any(not b["mid"].startswith("$") for b in series_branches)
            mid_gap = 35 if has_named_mid else 25
            y_top_c = tick(up(body[3]) - max_top_span / 2 - 20)
            y_bot_c = tick(y_top_c - max_top_span / 2 - mid_gap - max_bot_span / 2)
            bx = tick(used_sides[0] + 75)
            placed_b = []
            for b in series_branches:
                top_r, bot_r = b["top_r"], b["bot_r"]
                top_net, mid, bot_net = b["top_net"], b["mid"], b["bot_net"]
                rot_top = d.orient(top_r, top_net, 90)
                rot_bot = d.orient(bot_r, bot_net, 270)
                d.put(top_r, bx, y_top_c, rot_top)
                d.put(bot_r, bx, y_bot_c, rot_bot)
                t_top_hi = d.terminal(top_r, top_net)
                t_top_mid = d.terminal(top_r, mid)
                t_bot_mid = d.terminal(bot_r, mid)
                t_bot_lo = d.terminal(bot_r, bot_net)
                d.path(t_top_mid, t_bot_mid, net=mid)
                extra_right = 0
                if mid.startswith("$"):
                    wired_anon_nets.add(mid)
                else:
                    mid_y = tick((d.pos(t_top_mid)[1] + d.pos(t_bot_mid)[1]) / 2)
                    mlen = max(40, up(_textwidth(mid) + 24))
                    d.path((bx, mid_y), (bx + mlen, mid_y), net=mid, label=True)
                    extra_right = max(extra_right, mlen)
                if top_net not in rails and not top_net.startswith("$"):
                    extra_right = max(extra_right, max(45, up(_textwidth(top_net) + 24)))
                if bot_net not in rails and not bot_net.startswith("$"):
                    extra_right = max(extra_right, max(45, up(_textwidth(bot_net) + 24)))
                placed_b.append({
                    "bx": bx,
                    "top_net": top_net,
                    "bot_net": bot_net,
                    "t_top": t_top_hi,
                    "t_bot": t_bot_lo,
                })
                bx = tick(bx + max(55, extra_right + 30))
            top_bus_y = tick(max(d.pos(pb["t_top"])[1] for pb in placed_b) + 20)
            bot_bus_y = tick(min(d.pos(pb["t_bot"])[1] for pb in placed_b) - 20)
            # Wire top ends: merge contiguous same-rail runs into one shared horizontal bus + 1 flag.
            idx_i = 0
            while idx_i < len(placed_b):
                tn = placed_b[idx_i]["top_net"]
                if tn in rails:
                    idx_j = idx_i
                    while idx_j + 1 < len(placed_b) and placed_b[idx_j + 1]["top_net"] == tn:
                        idx_j += 1
                    run = placed_b[idx_i : idx_j + 1]
                    for pb in run:
                        d.path(pb["t_top"], (pb["bx"], top_bus_y), net=tn)
                    if len(run) > 1:
                        d.path((run[0]["bx"], top_bus_y), (run[-1]["bx"], top_bus_y), net=tn)
                    d.flag(tn, (run[0]["bx"], top_bus_y), 90, 15)
                    idx_i = idx_j + 1
                else:
                    pb = placed_b[idx_i]
                    d.path(pb["t_top"], (pb["bx"], top_bus_y), net=tn)
                    if not tn.startswith("$"):
                        wlen = max(45, up(_textwidth(tn) + 24))
                        d.path((pb["bx"], top_bus_y), (pb["bx"] + wlen, top_bus_y), net=tn, label=True)
                    idx_i += 1
            # Wire bottom ends: merge contiguous same-rail runs into one shared horizontal bus + 1 flag.
            idx_i = 0
            while idx_i < len(placed_b):
                bn = placed_b[idx_i]["bot_net"]
                if bn in rails:
                    idx_j = idx_i
                    while idx_j + 1 < len(placed_b) and placed_b[idx_j + 1]["bot_net"] == bn:
                        idx_j += 1
                    run = placed_b[idx_i : idx_j + 1]
                    for pb in run:
                        d.path(pb["t_bot"], (pb["bx"], bot_bus_y), net=bn)
                    if len(run) > 1:
                        d.path((run[0]["bx"], bot_bus_y), (run[-1]["bx"], bot_bus_y), net=bn)
                    d.flag(bn, (run[0]["bx"], bot_bus_y), 270, 15)
                    idx_i = idx_j + 1
                else:
                    pb = placed_b[idx_i]
                    d.path(pb["t_bot"], (pb["bx"], bot_bus_y), net=bn)
                    if not bn.startswith("$"):
                        wlen = max(45, up(_textwidth(bn) + 24))
                        d.path((pb["bx"], bot_bus_y), (pb["bx"] + wlen, bot_bus_y), net=bn, label=True)
                    idx_i += 1
            used_sides[0] = tick(bx + 15)

        # 2. Detect multi-element rail-tied passive banks (e.g. 4-5 pull-ups sharing one supply rail).
        rail_banks = defaultdict(list)
        for r in rem:
            if len(d.pinmap[r]) != 2:
                continue
            r_nets = [d.net(q) for q in d.pinmap[r]]
            rail_ns = [n for n in r_nets if n in rails]
            sig_ns = [n for n in r_nets if n not in rails]
            if len(rail_ns) == 1 and len(sig_ns) == 1 and not sig_ns[0].startswith("$"):
                rail_banks[rail_ns[0]].append((r, sig_ns[0]))
        banked = set()
        for rn, items in sorted(rail_banks.items()):
            if len(items) < 2:
                continue
            max_left = 0
            max_right = 0
            for r, sn in items:
                rot_r = d.orient(r, rn, 0)
                left_dx = min([0] + [d.mapped(q, rot_r)[0] for q in d.pinmap[r]])
                right_dx = max([0] + [d.mapped(q, rot_r)[0] for q in d.pinmap[r]])
                max_left = max(max_left, abs(left_dx) + max(45, up(_textwidth(sn) + 24)) + 20)
                max_right = max(max_right, abs(right_dx))
            bx = tick(used_sides[0] + max(75, max_left))
            bus_x = tick(bx + max_right + 20)
            ry = up(body[3])
            ys = []
            for idx, (r, sn) in enumerate(items):
                rot_r = d.orient(r, rn, 0)
                py = tick(ry - idx * 45)
                d.put(r, bx, py, rot_r)
                t_rail = d.terminal(r, rn)
                t_sig = d.terminal(r, sn)
                d.path(t_rail, (bus_x, d.pos(t_rail)[1]), net=rn)
                ys.append(d.pos(t_rail)[1])
                w_len = max(45, up(_textwidth(sn) + 24))
                d.path(t_sig, move(d.pos(t_sig), d.direction(t_sig), w_len), net=sn, label=True)
                banked.add(r)
            top_y, bot_y = max(ys), min(ys)
            d.path((bus_x, top_y), (bus_x, bot_y), net=rn)
            if rn in returns:
                d.flag(rn, (bus_x, bot_y), 270, 15)
            else:
                d.flag(rn, (bus_x, top_y), 90, 15)
            used_sides[0] = tick(bus_x + 25)
        rem = [r for r in rem if r not in banked]

        # 3. Fallback neat column for any remaining standalone passives (including AGND-GND / rail-to-rail bridges).
        if rem:
            max_left_reach = 0
            for r in rem:
                left_dx = min([0] + [d.mapped(q, 0)[0] for q in d.pinmap[r]])
                stub = max([45] + [up(_textwidth(d.net(q)) + 24) for q in d.pinmap[r] if not d.net(q).startswith("$")])
                max_left_reach = max(max_left_reach, abs(left_dx) + stub + 25)
            rx = tick(used_sides[0] + max(75, max_left_reach))
            ry = up(body[3])
            for idx, r in enumerate(rem):
                d.put(r, rx, ry - idx * 65, 0)
                for p in d.pinmap[r]:
                    n = d.net(p)
                    if n in rails:
                        tip = move(d.pos(p), d.direction(p), 15)
                        d.path(p, tip, net=n)
                        d.flag(n, tip, 270 if n in returns else 90, 15)
                    elif not n.startswith("$"):
                        w_len = max(45, up(_textwidth(n) + 24))
                        d.path(p, move(d.pos(p), d.direction(p), w_len), net=n, label=True)

    # Route remaining anonymous $ networks (excluding nets already explicitly wired above).
    for net in sorted({d.net(p) for r in d.roles for p in d.pinmap[r]} - wired_anon_nets):
        if not net.startswith("$"):
            continue
        pins = [p for r in d.roles for p in d.terminals(r, net)]
        if len(pins) > 1:
            connect_tree(d, net, pins, cross=12)
