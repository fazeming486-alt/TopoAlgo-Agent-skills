"""Generic analog front-end & op-amp signal-chain solver (non-inverting, follower, filtered multi-channel AFE)."""

from collections import defaultdict

from catalogue import number_key
from circuit import is_return_rail
from orthogonal import move, tick, up
from semantics import amplifier_channels
from structures import pair


def _is_return(net, returns_set):
    return net in returns_set or is_return_rail(net)


def _part_pins(graph, ref):
    prefix = ref + "."
    return sorted(p for p in graph.nets if p.startswith(prefix))


def _pin_name_map(spec, ref):
    for c in spec["connectivity"]["components"]:
        if c["id"] == ref:
            return {f"{ref}.{p['number']}": p["name"] for p in c["pins"]}
    return {}


def _two_pin_endpoints(graph, ref):
    pins = _part_pins(graph, ref)
    if len(pins) != 2:
        return None
    n0, n1 = graph.nets[pins[0]], graph.nets[pins[1]]
    if n0 == n1:
        return None
    return pins[0], pins[1], n0, n1


def discover_analog_chain(graph, spec, members):
    """Detect single- or multi-channel op-amp AFE / non-inverting / follower / filtered chains."""
    refs = set(members)
    rails = set(spec["intent"]["rails"])
    returns = set(spec["intent"].get("returns", ()))

    # 1. Identify single-channel op-amp cores (or split sub-units of dual/quad op-amps).
    opamps = []
    for r in sorted(refs, key=number_key):
        pnames = _pin_name_map(spec, r)
        if not pnames or len(pnames) > 8:
            continue
        chs = amplifier_channels(pnames)
        if len(chs) != 1:
            continue
        ch = chs[0]
        inv_p, inp_p, out_p = ch["sense"], ch["reference"], ch["output"]
        if not all(p in graph.nets for p in (inv_p, inp_p, out_p)):
            continue
        opamps.append(
            dict(
                core=r,
                invPin=inv_p,
                inpPin=inp_p,
                outPin=out_p,
                invNet=graph.nets[inv_p],
                inpNet=graph.nets[inp_p],
                outNet=graph.nets[out_p],
            )
        )

    if not opamps:
        return None

    # Keep pure single-channel inverting-only topologies with existing inverting.py for 100% compatibility.
    qualifies = len(opamps) >= 2
    for oa in opamps:
        if not _is_return(oa["inpNet"], returns) or oa["outNet"] == oa["invNet"]:
            qualifies = True
    if not qualifies:
        return None

    # 2. Classify all remaining members (must be 2-pin passives cleanly bound to one op-amp or supply rail).
    op_cores = {oa["core"] for oa in opamps}
    passives = {}
    for r in sorted(refs - op_cores, key=number_key):
        ep = _two_pin_endpoints(graph, r)
        if not ep:
            return None
        passives[r] = ep

    # Helper to find which non-rail nets belong to each op-amp.
    claimed = set(op_cores)
    decouple = []
    channels = []

    # Collect supply/return decoupling capacitors first.
    for r, (_p0, _p1, n0, n1) in sorted(passives.items(), key=lambda kv: number_key(kv[0])):
        is_r0 = _is_return(n0, returns)
        is_r1 = _is_return(n1, returns)
        if (n0 in rails and not is_r0 and is_r1) or (n1 in rails and not is_r1 and is_r0):
            decouple.append(
                dict(
                    ref=r,
                    supply=n0 if not is_r0 else n1,
                    ret=n1 if not is_r0 else n0,
                )
            )
            claimed.add(r)

    # Map remaining passives to each op-amp channel.
    for oa in opamps:
        inv_net = oa["invNet"]
        inp_net = oa["inpNet"]
        out_net = oa["outNet"]
        follower = out_net == inv_net

        feedback = []
        gain_gnd = []
        in_shunt = []
        in_series = []
        out_series = []
        out_shunt = []

        # Pass A: direct feedback (OUT <-> IN-), gain-to-ground (IN- <-> return), input shunt (IN+ <-> return).
        for r, (_p0, _p1, n0, n1) in sorted(passives.items(), key=lambda kv: number_key(kv[0])):
            if r in claimed:
                continue
            pair_set = {n0, n1}
            if not follower and pair_set == {out_net, inv_net}:
                feedback.append(r)
                claimed.add(r)
            elif inv_net in pair_set and (_is_return(n0, returns) or _is_return(n1, returns)):
                gain_gnd.append(r)
                claimed.add(r)
            elif inp_net in pair_set and (_is_return(n0, returns) or _is_return(n1, returns)):
                in_shunt.append(r)
                claimed.add(r)

        # Pass B: walk upstream series chain feeding IN+ (up to 3 series elements).
        cur_in = inp_net
        for _ in range(3):
            if cur_in in rails or _is_return(cur_in, returns):
                break
            cands = [
                r
                for r, (_p0, _p1, n0, n1) in sorted(passives.items(), key=lambda kv: number_key(kv[0]))
                if r not in claimed and cur_in in (n0, n1) and not (_is_return(n0, returns) or _is_return(n1, returns))
                and out_net not in (n0, n1) and inv_net not in (n0, n1)
            ]
            if len(cands) != 1:
                break
            r = cands[0]
            _p0, _p1, n0, n1 = passives[r]
            nxt = n1 if n0 == cur_in else n0
            in_series.insert(0, r)
            claimed.add(r)
            cur_in = nxt

        # Pass C: optional output RC anti-aliasing filter (series passive on OUT -> filtered net + optional shunt cap to return).
        cur_out = out_net
        out_cands = [
            r
            for r, (_p0, _p1, n0, n1) in sorted(passives.items(), key=lambda kv: number_key(kv[0]))
            if r not in claimed and cur_out in (n0, n1) and not (_is_return(n0, returns) or _is_return(n1, returns))
            and inp_net not in (n0, n1) and inv_net not in (n0, n1)
        ]
        if len(out_cands) == 1:
            r = out_cands[0]
            _p0, _p1, n0, n1 = passives[r]
            filt_net = n1 if n0 == cur_out else n0
            out_series.append(r)
            claimed.add(r)
            cur_out = filt_net
            for rs, (_sp0, _sp1, sn0, sn1) in sorted(passives.items(), key=lambda kv: number_key(kv[0])):
                if rs in claimed:
                    continue
                if filt_net in (sn0, sn1) and (_is_return(sn0, returns) or _is_return(sn1, returns)):
                    out_shunt.append(rs)
                    claimed.add(rs)

        # Also check shunt directly on OUT if no series output resistor.
        if not out_series:
            for rs, (_sp0, _sp1, sn0, sn1) in sorted(passives.items(), key=lambda kv: number_key(kv[0])):
                if rs in claimed:
                    continue
                if out_net in (sn0, sn1) and (_is_return(sn0, returns) or _is_return(sn1, returns)):
                    out_shunt.append(rs)
                    claimed.add(rs)

        channels.append(
            dict(
                core=oa["core"],
                invPin=oa["invPin"],
                inpPin=oa["inpPin"],
                outPin=oa["outPin"],
                invNet=inv_net,
                inpNet=inp_net,
                outNet=out_net,
                inputNet=cur_in,
                outputNet=cur_out,
                mode="follower" if follower else "gain",
                feedback=feedback,
                gainGnd=gain_gnd,
                inShunt=in_shunt,
                inSeries=in_series,
                outSeries=out_series,
                outShunt=out_shunt,
            )
        )

    # Every member in the zone must be cleanly accounted for.
    if claimed != refs:
        return None

    return dict(
        core=[ch["core"] for ch in channels],
        channels=channels,
        decouple=decouple,
    )


def _orient_opamp(d, core, inv_pin, inp_pin, out_pin):
    """Choose (angle, mirror) with IN+/IN- facing left (180), OUT facing right (0), preferring IN- above IN+."""
    best = None
    for angle in (0, 90, 180, 270):
        _, iy, ia = d.mapped(inv_pin, angle)
        _, py, pa = d.mapped(inp_pin, angle)
        _, oy, oa = d.mapped(out_pin, angle)
        if ia == 180 and pa == 180 and oa == 0:
            score = (0 if iy > py else 1, angle)
            if best is None or score < best[0]:
                best = (score, angle, False)
    if best is None:
        angle = d.orient_core(core, [(inv_pin, 180), (inp_pin, 180), (out_pin, 0)])
        return angle, False
    return best[1], best[2]


def _place_vertical_to_return(d, ref, top_net, ret_net, x, y_top, drop=55):
    """Place a 2-pin passive vertically hanging down from (x, y_top) to return flag."""
    y_bot = tick(y_top - drop)
    pair(d, ref, top_net, (x, y_top), (x, y_bot))
    d.flag(ret_net, (x, y_bot), 270, length=10)
    return y_bot


def draw_analog_chain(d):
    """Draw single- or multi-channel op-amp AFE with feedback strictly above body and zero crossings."""
    meta = d.policy["analogChain"]
    channels = meta["channels"]
    decouple = meta.get("decouple", [])
    rails = set(d.spec["intent"]["rails"])
    returns = set(d.spec["intent"].get("returns", ()))

    step_x = 55 if len(channels) >= 3 else 65
    ch_pitch_y = 240 if len(channels) >= 3 else 260

    # Pre-calculate max input chain width so all channels align vertically by op-amp column.
    max_in_steps = max((len(ch["inSeries"]) for ch in channels), default=0)
    op_cx = tick(max_in_steps * step_x + 120)

    # Track how many local flags are emitted per rail to register clean local-flag exceptions.
    top_y = 0
    flag_counts = defaultdict(int)

    def _emit_flag(net, pt, direction, length=10):
        d.flag(net, pt, direction, length=length)
        flag_counts[net] += 1

    # Match each decoupling capacitor to its owner channel (via pinOwners or first matching supply pin).
    pin_owners = d.spec["intent"].get("pinOwners") or {}
    ch_decouple = defaultdict(list)
    unassigned_decouple = []
    core_to_idx = {ch["core"]: idx for idx, ch in enumerate(channels)}
    for dec in decouple:
        owner_pin = pin_owners.get(dec["ref"])
        owner_core = owner_pin.rsplit(".", 1)[0] if owner_pin else None
        if owner_core in core_to_idx:
            ch_decouple[core_to_idx[owner_core]].append(dec)
        elif channels:
            ch_decouple[0].append(dec)
        else:
            unassigned_decouple.append(dec)

    for idx, ch in enumerate(channels):
        cy = tick(-idx * ch_pitch_y)
        core = ch["core"]
        inv_p, inp_p, out_p = ch["invPin"], ch["inpPin"], ch["outPin"]
        inv_net, inp_net, out_net = ch["invNet"], ch["inpNet"], ch["outNet"]

        angle, mirror = _orient_opamp(d, core, inv_p, inp_p, out_p)
        d.put(core, op_cx, cy, angle, mirror)

        body = d.parts[d.roles[core]]["bbox"]
        body_left, body_bot, body_right, body_top = body
        inv_xy = d.pins[inv_p][:2]
        inp_xy = d.pins[inp_p][:2]
        out_xy = d.pins[out_p][:2]

        local_decs = ch_decouple.get(idx, [])
        # 1. Op-amp auxiliary supply & return pins (VCC/V+ up, GND/V- down), directly wiring local decoupling caps.
        extra_right = 0
        extra_top = 0
        extra_bot = 0
        for p in d.pinmap[core]:
            if p in (inv_p, inp_p, out_p):
                continue
            pnet = d.net(p)
            px, py, pdir = d.pins[p]
            if _is_return(pnet, returns):
                _emit_flag(pnet, (px, py), 270 if pdir in (90, 270) else pdir, length=10)
                if py <= body_bot + 5:
                    extra_bot = max(extra_bot, int(max(body_bot - py, 0)) + 55)
            else:
                matching = [dec for dec in local_decs if dec["supply"] == pnet]
                if matching:
                    tap_y = tick(py + 15)
                    d.path((px, py), (px, tap_y), net=pnet)
                    _emit_flag(pnet, (px, tap_y), 90, length=10)
                    for di, dec in enumerate(matching):
                        dy = tick(tap_y + di * 30)
                        if di > 0:
                            d.path((px, tap_y + (di - 1) * 30), (px, dy), net=pnet)
                        dx_end = tick(px + 55)
                        pair(d, dec["ref"], pnet, (px, dy), (dx_end, dy))
                        _emit_flag(dec["ret"], (dx_end, dy), 270, length=10)
                        extra_right = max(extra_right, int(dx_end - max(body_right, out_xy[0])) + 25)
                        extra_top = max(extra_top, int(dy - max(body_top, inv_xy[1], out_xy[1])) + 45)
                else:
                    _emit_flag(pnet, (px, py), 90 if pdir in (90, 270) else pdir, length=10)

        # 2. Feedback loop strictly on the same vertical side as IN- (above when IN- >= IN+, below when IN- < IN+)
        # so the feedback riser NEVER crosses the IN+ input signal path!
        x_inv_riser = tick(min(body_left, inv_xy[0]) - 20)
        x_out_riser = tick(max(body_right, out_xy[0]) + max(20, extra_right))
        inv_above = inv_xy[1] >= inp_xy[1]
        if inv_above:
            fb_base_y = tick(max(body_top, inv_xy[1], out_xy[1]) + max(55, extra_top))
            fb_step = 35
            top_y = max(top_y, fb_base_y + 35)
        else:
            fb_base_y = tick(min(body_bot, inv_xy[1], out_xy[1]) - max(55, extra_bot))
            fb_step = -35
            top_y = max(top_y, max(body_top, inp_xy[1], out_xy[1]) + max(55, extra_top))

        is_follower = ch.get("mode") == "follower" or ch.get("follower") in (True, "yes")
        if is_follower:
            # Unity-gain buffer U-loop cleanly clear of body.
            d.path(inv_xy, (x_inv_riser, inv_xy[1]), (x_inv_riser, fb_base_y), (x_out_riser, fb_base_y), (x_out_riser, out_xy[1]), out_xy, net=inv_net)
        elif ch["feedback"]:
            d.path(inv_xy, (x_inv_riser, inv_xy[1]), (x_inv_riser, fb_base_y), net=inv_net)
            d.path(out_xy, (x_out_riser, out_xy[1]), (x_out_riser, fb_base_y), net=out_net)
            for fi, fb_ref in enumerate(ch["feedback"]):
                fy = tick(fb_base_y + fi * fb_step)
                if fi > 0:
                    d.path((x_inv_riser, fb_base_y + (fi - 1) * fb_step), (x_inv_riser, fy), net=inv_net)
                    d.path((x_out_riser, fb_base_y + (fi - 1) * fb_step), (x_out_riser, fy), net=out_net)
                pair(d, fb_ref, inv_net, (x_inv_riser, fy), (x_out_riser, fy))
                if inv_above:
                    top_y = max(top_y, fy + 35)
        else:
            # Open-loop / comparator style: stub IN- outward if named.
            if not inv_net.startswith("$"):
                d.port((x_inv_riser, inv_xy[1]), 180, inv_net)
                d.path(inv_xy, (x_inv_riser, inv_xy[1]), net=inv_net)

        # 3. Gain-to-ground resistor(s) on IN- placed horizontally to the LEFT of x_inv_riser at fb_base_y,
        # dropping cleanly to AGND/GND clear of the IN+ signal path (zero crossings guaranteed!).
        for gi, g_ref in enumerate(ch["gainGnd"]):
            gy = tick(fb_base_y + gi * fb_step)
            if gi > 0:
                d.path((x_inv_riser, fb_base_y + (gi - 1) * fb_step), (x_inv_riser, gy), net=inv_net)
            ret_net = d.other(g_ref, inv_net)
            gx_end = tick(x_inv_riser - step_x)
            pair(d, g_ref, inv_net, (x_inv_riser, gy), (gx_end, gy))
            _emit_flag(ret_net, (gx_end, gy), 270, length=10)

        # 4. Non-inverting input chain on IN+ (strictly left-to-right at y = inp_xy[1]).
        in_y = inp_xy[1]
        x_in_tap = tick(x_inv_riser - 25)
        if _is_return(inp_net, returns):
            d.path(inp_xy, (x_in_tap, in_y), net=inp_net)
            _emit_flag(inp_net, (x_in_tap, in_y), 270, length=10)
        else:
            d.path(inp_xy, (x_in_tap, in_y), net=inp_net)
            cur_x = x_in_tap
            # Optional shunt bias / input filter cap(s) dropping straight DOWN from IN+.
            for si, s_ref in enumerate(ch["inShunt"]):
                sx = tick(cur_x - si * 40)
                if si > 0:
                    d.path((cur_x - (si - 1) * 40, in_y), (sx, in_y), net=inp_net)
                ret_net = d.other(s_ref, inp_net)
                _place_vertical_to_return(d, s_ref, inp_net, ret_net, sx, in_y, drop=55)
                flag_counts[ret_net] += 1
            if ch["inShunt"]:
                cur_x = tick(cur_x - (len(ch["inShunt"]) - 1) * 40)

            # Series input chain walking leftward from cur_x.
            cur_net = inp_net
            for s_ref in reversed(ch["inSeries"]):
                nxt_net = d.other(s_ref, cur_net)
                nxt_x = tick(cur_x - step_x)
                pair(d, s_ref, cur_net, (cur_x, in_y), (nxt_x, in_y))
                cur_x = nxt_x
                cur_net = nxt_net

            if not cur_net.startswith("$"):
                d.port((cur_x, in_y), 180, cur_net)

        # 5. Output stage (optional series R + shunt C anti-aliasing filter, strictly left-to-right at y = out_xy[1]).
        out_y = out_xy[1]
        cur_ox = x_out_riser
        cur_onet = out_net
        if not ch["feedback"] and not is_follower:
            d.path(out_xy, (cur_ox, out_y), net=out_net)
        for o_ref in ch["outSeries"]:
            nxt_onet = d.other(o_ref, cur_onet)
            nxt_ox = tick(cur_ox + step_x)
            pair(d, o_ref, cur_onet, (cur_ox, out_y), (nxt_ox, out_y))
            cur_ox = nxt_ox
            cur_onet = nxt_onet
        for ci, c_ref in enumerate(ch["outShunt"]):
            cx = tick(cur_ox + ci * 40)
            if ci > 0:
                d.path((cur_ox + (ci - 1) * 40, out_y), (cx, out_y), net=cur_onet)
            ret_net = d.other(c_ref, cur_onet)
            _place_vertical_to_return(d, c_ref, cur_onet, ret_net, cx, out_y, drop=55)
            flag_counts[ret_net] += 1
        if ch["outShunt"]:
            cur_ox = tick(cur_ox + (len(ch["outShunt"]) - 1) * 40)
        if not cur_onet.startswith("$"):
            d.port((cur_ox, out_y), 0, cur_onet)

    # 6. Any unassigned decoupling capacitors placed cleanly above the first channel.
    if unassigned_decouple:
        for di, dec in enumerate(unassigned_decouple):
            dec_x = tick(op_cx + 35 + di * 45)
            dy_bot = tick(top_y + 25)
            dy_top = tick(dy_bot + 55)
            pair(d, dec["ref"], dec["supply"], (dec_x, dy_top), (dec_x, dy_bot))
            _emit_flag(dec["supply"], (dec_x, dy_top), 90, length=10)
            _emit_flag(dec["ret"], (dec_x, dy_bot), 270, length=10)

    for rail_net, cnt in sorted(flag_counts.items()):
        if cnt > 1:
            d.island(rail_net, "模拟前端各通道及偏置/滤波支路就近独立立电源与地旗标，避免跨信号链拉长总线")
