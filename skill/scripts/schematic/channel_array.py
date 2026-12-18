"""Generic repeated multi-channel I/O array solver (optocouplers, relays, isolated DI/DO banks)."""

from collections import defaultdict

from catalogue import number_key
from circuit import is_return_rail
from orthogonal import connect_tree, move, tick, up


def _is_return(net, returns_set):
    return net in returns_set or is_return_rail(net)


def _part_pins_in_graph(graph, ref):
    prefix = ref + "."
    return sorted(p for p in graph.nets if p.startswith(prefix))


def discover_channel_array(graph, spec, members):
    """Detect N >= 2 isomorphic independent channels sharing power/ground rails."""
    refs = set(members)
    rails = set(spec["intent"]["rails"])
    returns = set(spec["intent"].get("returns", ()))

    # Build non-rail adjacency graph within the zone.
    net_to_parts = defaultdict(set)
    part_rails = defaultdict(set)
    for pin, net in graph.nets.items():
        ref = pin.rsplit(".", 1)[0]
        if ref not in refs:
            continue
        if net in rails or _is_return(net, returns):
            part_rails[ref].add(net)
        else:
            net_to_parts[net].add(ref)

    adj = {r: set() for r in refs}
    for parts in net_to_parts.values():
        if len(parts) > 1:
            for a in parts:
                adj[a].update(parts - {a})

    # Extract connected components (candidate channels).
    seen = set()
    clusters = []
    for r in sorted(refs, key=number_key):
        if r in seen:
            continue
        comp = []
        stack = [r]
        seen.add(r)
        while stack:
            cur = stack.pop()
            comp.append(cur)
            for nxt in adj[cur]:
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        clusters.append(sorted(comp, key=number_key))

    if len(clusters) < 2:
        return None

    # Every cluster must have at least one multi-pin core (>= 3 pins) and identical structural signature.
    signatures = []
    channels = []
    shared_rails_per_ch = []
    for comp in clusters:
        multi = sorted(
            [r for r in comp if len(_part_pins_in_graph(graph, r)) >= 3],
            key=lambda r: (-len(_part_pins_in_graph(graph, r)), number_key(r)),
        )
        if not multi:
            return None
        sig = tuple(sorted((graph.kind.get(r, "unknown"), len(_part_pins_in_graph(graph, r))) for r in comp))
        signatures.append(sig)
        ch_rails = set().union(*(part_rails[r] for r in comp))
        shared_rails_per_ch.append(ch_rails)
        channels.append(dict(core=multi[0], companions=multi[1:], members=comp))

    if len(set(signatures)) != 1:
        return None
    # Require at least one shared rail across all channels (common supply or ground domain).
    common_rails = set.intersection(*shared_rails_per_ch) if shared_rails_per_ch else set()
    if not common_rails:
        return None

    channels.sort(key=lambda ch: number_key(ch["core"]))
    return dict(
        core=[ch["core"] for ch in channels],
        channels=channels,
        commonRails=sorted(common_rails),
    )


def _orient_companion_to_face(d, ref, shared_nets, target_dir):
    """Rotate/mirror companion multi-pin part so pins on shared_nets face target_dir."""
    shared_pins = [p for p in d.pinmap[ref] if d.net(p) in shared_nets]
    if not shared_pins:
        return 0, False

    def score(angle, mirror):
        loss = 0
        for p in shared_pins:
            _, _, rot = d.mapped(p, 0)
            eff = ((180 - rot if mirror else rot) + angle) % 360
            if eff != target_dir:
                loss += 1
        return (loss, int(mirror), int(angle != 0), angle)

    best = min(
        ((score(a, m), a, m) for m in (False, True) for a in (0, 90, 180, 270)),
        key=lambda x: x[0],
    )
    return best[1], best[2]


def _place_single_channel(d, ch, origin_x, origin_y, rails, returns):
    """Place one channel cleanly around (origin_x, origin_y) and return its bounding box."""
    c0 = ch["core"]
    companions = list(ch["companions"])
    members = list(ch["members"])
    passives = [r for r in members if r != c0 and r not in companions and len(d.pinmap[r]) == 2]

    before_wires = len(d.wires)
    before_marks = len(d.marks)

    d.put(c0, origin_x, origin_y, 0)
    c0_box = d.parts[d.roles[c0]]["bbox"]
    wired_pins = set()
    used_passives = set()
    placed_refs = [c0]

    # 1. Place companion multi-pin part(s) (e.g. relay + companion terminal block).
    for comp in companions:
        c0_nets = {d.net(p) for p in d.pinmap[c0]} - rails
        comp_nets = {d.net(p) for p in d.pinmap[comp]} - rails
        shared = c0_nets & comp_nets
        if not shared:
            continue
        c0_shared_pins = [p for p in d.pinmap[c0] if d.net(p) in shared]
        # Majority exit side on c0.
        right_cnt = sum(1 for p in c0_shared_pins if d.direction(p) == 0)
        left_cnt = sum(1 for p in c0_shared_pins if d.direction(p) == 180)
        side_dir = 0 if right_cnt >= left_cnt else 180
        sign = 1 if side_dir == 0 else -1
        face_dir = 180 if side_dir == 0 else 0
        comp_ang, comp_mir = _orient_companion_to_face(d, comp, shared, face_dir)
        comp_box0 = d.symbol(comp, comp_ang)[0]
        corridor = 45 + 10 * max(0, len(shared) - 1)
        if sign > 0:
            comp_x = tick(up(c0_box[2]) + corridor + up(-comp_box0[0]))
        else:
            comp_x = tick(-up(-c0_box[0]) - corridor - up(comp_box0[2]))
        d.put(comp, comp_x, origin_y, comp_ang, comp_mir)
        placed_refs.append(comp)

        # Route shared nets cleanly with monotonic non-crossing jogs.
        pairs = []
        for net in sorted(shared):
            p_a = [p for p in d.terminals(c0, net)]
            p_b = [p for p in d.terminals(comp, net)]
            if p_a and p_b:
                pairs.append((d.pos(p_a[0])[1], net, p_a[0], p_b[0]))
        pairs.sort(key=lambda item: -item[0])
        mid_base = tick((c0_box[2] + d.parts[d.roles[comp]]["bbox"][0]) / 2) if sign > 0 else tick((c0_box[0] + d.parts[d.roles[comp]]["bbox"][2]) / 2)
        for idx, (_, net, pa, pb) in enumerate(pairs):
            ax, ay = d.pos(pa)
            bx, by = d.pos(pb)
            if ay == by:
                d.path(pa, pb, net=net)
            else:
                jog_x = tick(mid_base + (idx - (len(pairs) - 1) / 2.0) * 10)
                d.path(pa, (jog_x, ay), (jog_x, by), pb, net=net)
            d.require(pa, pb)
            wired_pins.add(pa)
            wired_pins.add(pb)

    # 2. Classify passives attached to c0 pins:
    #    - parallel/flyback passive across two pins of c0
    #    - series passive between a c0 pin (local net) and an external/rail net
    #    - rail-tied pull-up/pull-down/filter passive attached to a c0 pin net
    c0_pin_by_net = defaultdict(list)
    for p in d.pinmap[c0]:
        if p not in wired_pins:
            c0_pin_by_net[d.net(p)].append(p)

    # 2a. Flyback / parallel passives bridging two distinct pins of c0.
    for r in list(passives):
        if r in used_passives:
            continue
        rnets = list(d.networks(r))
        if len(rnets) != 2:
            continue
        n1, n2 = rnets
        if n1 in c0_pin_by_net and n2 in c0_pin_by_net:
            p1 = c0_pin_by_net[n1][0]
            p2 = c0_pin_by_net[n2][0]
            if d.direction(p1) == d.direction(p2) and d.direction(p1) in (0, 180):
                side_dir = d.direction(p1)
                sign = -1 if side_dir == 180 else 1
                x1, y1 = d.pos(p1)
                x2, y2 = d.pos(p2)
                top_p, bot_p = (p1, p2) if y1 > y2 else (p2, p1)
                top_n, bot_n = d.net(top_p), d.net(bot_p)
                tx, ty = d.pos(top_p)
                bx, by = d.pos(bot_p)
                rx = tick((tx if sign < 0 else max(tx, bx)) + sign * 30)
                r_rot = d.orient(r, top_n, 90)
                r_box = d.symbol(r, r_rot)[0]
                r_h = r_box[3] - r_box[1]
                mid_y = tick((ty + by) / 2)
                top_rail_y = max(ty, tick(mid_y + r_h / 2 + 10))
                bot_rail_y = min(by, tick(mid_y - r_h / 2 - 10))
                d.put(r, rx, mid_y, r_rot)
                placed_refs.append(r)
                d.path(top_p, (rx, ty), (rx, top_rail_y), d.terminal(r, top_n), net=top_n)
                d.path(bot_p, (rx, by), (rx, bot_rail_y), d.terminal(r, bot_n), net=bot_n)
                d.require(top_p, d.terminal(r, top_n))
                d.require(bot_p, d.terminal(r, bot_n))
                # Emit supply/return flag or external port on the outer side of the flyback stub.
                for pin_end, net_end, y_end in ((top_p, top_n, top_rail_y), (bot_p, bot_n, bot_rail_y)):
                    if net_end in rails:
                        is_ret = _is_return(net_end, returns)
                        d.flag(net_end, (rx, y_end), 270 if is_ret else 90, 10)
                    elif not net_end.startswith("$"):
                        d.port((rx, y_end), side_dir, net_end, 25)
                    wired_pins.add(pin_end)
                used_passives.add(r)

    # 2b. Per-pin series & pull-up/pull-down/filter passives on c0.
    for p in sorted(d.pinmap[c0], key=lambda k: (-d.pos(k)[1], k)):
        if p in wired_pins:
            continue
        pnet = d.net(p)
        pdir = d.direction(p)
        px, py = d.pos(p)
        if pdir not in (0, 180):
            continue
        sign = -1 if pdir == 180 else 1
        inward_dir = 0 if pdir == 180 else 180

        attached = [r for r in passives if r not in used_passives and pnet in d.networks(r)]
        if not attached:
            continue

        # Separate rail-tied passives (pull-up / pull-down / filter cap) from series passives.
        rail_ties = [r for r in attached if d.other(r, pnet) in rails]
        series_list = [r for r in attached if r not in rail_ties]

        cur_x = px
        # Place rail-tied passives at a clean X offset first if there's also a series passive,
        # or right outside the pin if there's no series passive.
        for idx, r in enumerate(rail_ties):
            r_rail = d.other(r, pnet)
            is_ret = _is_return(r_rail, returns)
            tap_x = tick(px + sign * (20 + idx * 35))
            r_rot = d.orient(r, pnet, 90 if is_ret else 270)
            r_box = d.symbol(r, r_rot)[0]
            if is_ret:
                ry = tick(py - 15 - up(r_box[3]))
            else:
                ry = tick(py + 15 + up(-r_box[1]))
            d.put(r, tap_x, ry, r_rot)
            placed_refs.append(r)
            d.path((cur_x, py) if cur_x != px else p, (tap_x, py), d.terminal(r, pnet), net=pnet)
            d.require(p, d.terminal(r, pnet))
            d.flag(r_rail, d.terminal(r, r_rail), 270 if is_ret else 90, 10)
            used_passives.add(r)
            cur_x = tap_x

        if series_list:
            r = series_list[0]
            ext_net = d.other(r, pnet)
            r_rot = d.orient(r, pnet, inward_dir)
            r_box = d.symbol(r, r_rot)[0]
            half_w = max(up(-r_box[0]), up(r_box[2]))
            rx = tick(cur_x + sign * (20 + half_w))
            d.put(r, rx, py, r_rot)
            placed_refs.append(r)
            d.path((cur_x, py) if cur_x != px else p, d.terminal(r, pnet), net=pnet)
            d.require(p, d.terminal(r, pnet))
            used_passives.add(r)
            out_t = d.terminal(r, ext_net)
            if ext_net in rails:
                is_ret = _is_return(ext_net, returns)
                ox, oy = d.pos(out_t)
                tip = (ox + sign * 15, oy)
                d.path(out_t, tip, net=ext_net)
                d.flag(ext_net, tip, 270 if is_ret else 90, 10)
            elif not ext_net.startswith("$"):
                d.port(out_t, pdir, ext_net, 25)
            wired_pins.add(p)
        elif rail_ties:
            if not pnet.startswith("$") and pnet not in rails:
                d.port((cur_x, py), pdir, pnet, 25)
            wired_pins.add(p)

    # 3. Terminate any remaining unwired rail or interface pins on c0 and companions.
    for ref in [c0] + companions:
        for p in d.pinmap[ref]:
            if p in wired_pins:
                continue
            net = d.net(p)
            pdir = d.direction(p)
            px, py = d.pos(p)
            if net in rails:
                is_ret = _is_return(net, returns)
                if pdir in (0, 180):
                    sign = 1 if pdir == 0 else -1
                    tip = (px + sign * 15, py)
                    d.path(p, tip, net=net)
                    d.flag(net, tip, 270 if is_ret else 90, 10)
                else:
                    d.flag(net, p, pdir, 15)
                wired_pins.add(p)
            elif not net.startswith("$"):
                d.port(p, pdir, net, 25)
                wired_pins.add(p)

    # Compute exact bounding box of this channel (parts + wires + marks).
    xs = []
    ys = []
    for ref in placed_refs:
        b = d.parts[d.roles[ref]]["bbox"]
        xs.extend([b[0], b[2]])
        ys.extend([b[1], b[3]])
    for w in d.wires[before_wires:]:
        for pt in w["points"]:
            xs.append(pt[0])
            ys.append(pt[1])
        if w.get("label"):
            lx, ly = w["points"][-1]
            lbl = w["label"] if isinstance(w["label"], str) else str(w.get("net", ""))
            xs.extend([lx - len(lbl) * 8, lx + len(lbl) * 8])
            ys.extend([ly - 15, ly + 15])
    for m in d.marks[before_marks:]:
        xs.extend([m["x"] - 20, m["x"] + 20])
        ys.extend([m["y"] - 20, m["y"] + 20])
    return min(xs), min(ys), max(xs), max(ys)


def draw_channel_array(d):
    """Arrange N isomorphic channels on an exact uniform row/column grid."""
    meta = d.policy["channelArray"]
    channels = meta["channels"]
    rails = set(d.spec["intent"]["rails"])
    returns = set(d.spec["intent"].get("returns", ()))

    n_ch = len(channels)
    # <= 4 channels: single crisp vertical column; > 4 channels: 2 balanced columns.
    rows_per_col = n_ch if n_ch <= 4 else (n_ch + 1) // 2

    # Place channel 0 at (0, 0) to measure its exact footprint for uniform grid pitch.
    x0, y0, x1, y1 = _place_single_channel(d, channels[0], 0, 0, rails, returns)
    pitch_y = tick((y1 - y0) + 50)
    pitch_x = tick((x1 - x0) + 80)

    for idx in range(1, n_ch):
        col = idx // rows_per_col
        row = idx % rows_per_col
        cx = col * pitch_x
        cy = -row * pitch_y
        _place_single_channel(d, channels[idx], cx, cy, rails, returns)

    # Declare local rail islands so per-channel supply/return flags pass connectivity audit cleanly.
    used_rails = sorted({d.net(p) for r in d.roles for p in d.pinmap[r]} & rails)
    for rail in used_rails:
        d.island(rail, "多路同构通道阵列各通道就近立供电/回流 flag，避免长线跨通道缠绕")

    # Fallback orthogonal routing for any residual multi-pin local nets.
    for net in sorted({d.net(p) for r in d.roles for p in d.pinmap[r]} - rails):
        pins = [p for r in d.roles for p in d.terminals(r, net)]
        if len(pins) > 1 and net not in {w["net"] for w in d.wires}:
            connect_tree(d, net, pins, cross=10)
