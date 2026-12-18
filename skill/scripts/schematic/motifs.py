"""Topology-directed local coordinates. No device UUIDs, designators or page positions."""

from collections import defaultdict
from itertools import product

from geometry import flag_area, label_area
from layout import Drawing, branch_families, place_branches, rotate
from orthogonal import cells, connect_tree, grow, move, tick, up


class Zone(Drawing):
    def __init__(self, spec, measure, shapes, z, intent, variant):
        super().__init__(spec, measure, {})
        self.area(z)
        self.policy = intent
        self.shapes = shapes
        self.variation = variant
        self.pad = 10 + 5 * (variant % 2)
        self.common = spec["intent"]["rails"][-1]
        self.supplies = spec["intent"]["rails"][:-1]
        self.reserved = []
        self.pinmap = defaultdict(list)
        for role, key in self.roles.items():
            for q in self.lib[self.refs[key]]["pins"]:
                pin = role + "." + q["pinNumber"]
                if self.key(pin) in self.nets:
                    self.pinmap[role].append(pin)
        self.core = intent["core"][0] if intent["core"] else None
        for role, pin in intent.get("owners", {}).items():
            if self.net(pin) not in self.networks(role):
                raise ValueError(("ownership", role, pin))
            self.bind_owner(role, pin)
        from semantics import pin_semantics

        self._sem_overrides = spec.get("semantics", {})
        self._sem_cache = {}
        self._pin_semantics = pin_semantics
        for group in intent.get("parallelGroups", []):
            if len({frozenset(self.networks(r)) for r in group}) != 1:
                raise ValueError(("unequal endpoints", group))
        self.pitch = max(
            50, up(max((self.span(r) for r in self.roles if len(self.pinmap[r]) == 2), default=30) + 10)
        ) + 5 * (variant % 2)

    def semantics_of(self, r):
        phys = self.refs[self.roles[r]].split("__")[0]
        if phys not in self._sem_cache:
            comp_id = self.roles[r]
            comp_meta = next((c for c in self.spec["connectivity"]["components"] if c["id"] == comp_id), {})
            lib_comp = self.lib[self.refs[comp_id]]
            card = dict(
                code=phys,
                kind=self.kind_guess(phys, comp_meta.get("footprint", "")),
                footprint=comp_meta.get("footprint", ""),
                units=[{"pins": lib_comp["pins"]}],
            )
            self._sem_cache[phys] = self._pin_semantics(card, self._sem_overrides.get(phys))
        return self._sem_cache[phys]

    def kind_guess(self, phys, footprint=""):
        foot = (footprint or "").upper()
        if foot.startswith(("RES-", "R0", "R1")):
            return "R"
        if foot.startswith(("CAP-", "C0", "C1")):
            return "C"
        if foot.startswith(("IND-", "L0", "L1")):
            return "L"
        if foot.startswith(("LED", "DIO-", "DO-", "SOD", "SMA", "SMB")):
            return "D"
        prefix = "".join(ch for ch in phys if ch.isalpha())
        return prefix if prefix in ("R", "C", "L", "D") else "IC"

    def card_kind(self, r):
        return self.semantics_of(r)["category"]

    def symbol(self, r, ang=0):
        return self.shapes[self.refs[self.roles[r]]][(ang % 360) // 90]

    def span(self, r):
        p = self.symbol(r)[1].values()
        return max(abs(a[0] - b[0]) + abs(a[1] - b[1]) for a in p for b in p)

    def networks(self, r):
        return {self.net(p) for p in self.pinmap[r]}

    def terminals(self, r, n):
        return [p for p in self.pinmap[r] if self.net(p) == n]

    def other(self, r, n):
        (k,) = self.networks(r) - {n}
        return k

    def mapped(self, p, angle):
        role, number = p.rsplit(".", 1)
        return self.symbol(role, angle)[1][number]

    def direction(self, p):
        return self.pins[self.key(p)][2]

    def orient_core(self, role, wanted):
        def rank(a):
            return (
                sum(1 if self.mapped(p, a)[2] != direction else 0 for p, direction in wanted),
                int(a != 0),
                a,
            )

        return min(range(0, 360, 90), key=rank)

    def bias(self, r, n, xx, yy, angle=90):
        self.put(r, xx, yy, self.orient(r, n, angle))

    def direct(self, p, q):
        self.path(p, q)
        self.require(p, q)

    def flag(self, n, pt, direction=None, length=15):
        kind = "ground" if n in self.spec["intent"].get("returns", [self.common]) else "power"
        default = 270 if kind == "ground" else 90
        angle = default if direction is None else direction
        target = move(self.pos(pt), angle, length)
        self.path(pt, target, net=n)
        self.mark(n, target, kind, (angle - default) % 360)

    def port(self, p, angle=None, n=None, length=0):
        n = n or self.net(p)
        angle = self.direction(p) if angle is None else angle
        cross_ports = self.spec["intent"].get("cross_ports") or {}
        if n in cross_ports:
            pkind = cross_ports[n]
            stub = max(length, 20)
            rot = (angle + (180 if pkind == "net_port_in" else 0)) % 360
            self.boundary_connection(p, rotate(stub, 0, angle), kind=pkind, rotation=rot, net=n)
            self.reserved.append(flag_area(self.marks[-1]))
            return
        length = max(length, up((len(n) * 5 + 4) * 2) if angle in (180,) else up(len(n) * 5 + 15))
        self.boundary_connection(p, rotate(length, 0, angle), net=n)
        self.reserved.append(label_area(self.wires[-1]))

    def ports(self, pins):
        groups = defaultdict(list)
        for p in pins:
            groups[self.direction(p)].append(p)
        for angle, ps in groups.items():
            if angle % 180 == 0:
                length = max(up(len(self.net(p)) * 10 + 10) for p in ps)
                for p in ps:
                    self.port(p, length=length)
                continue
            ps = sorted(ps, key=lambda p: self.pos(p)[0])
            pitch = max(25, up((self.pos(ps[-1])[0] - self.pos(ps[0])[0]) / max(1, len(ps) - 1)))
            start = tick((self.pos(ps[0])[0] + self.pos(ps[-1])[0] - pitch * (len(ps) - 1)) / 2)
            for j, p in enumerate(ps):
                x, y = self.pos(p)
                tap = start + j * pitch
                side = 1 if angle == 90 else -1
                dy = (3 + min(j, len(ps) - 1 - j)) * 5 * side
                self.path(p, (x, y + dy), (tap, y + dy))
                self.port((tap, y + dy), angle, self.net(p), 30)

    def island(self, n, why):
        self.exceptions.append([self.zone, n, why])

    def finish(self):
        if set(self.parts) != set(self.roles.values()):
            raise ValueError(("missing roles", set(self.roles.values()) - set(self.parts)))
        for row in self.policy.get("channels", []):
            if len(row) < 2:
                continue
            ids = [self.roles[r] for r in row]
            xs = [self.parts[k]["x"] for k in ids]
            ys = [self.parts[k]["y"] for k in ids]
            axis = "x" if max(xs) - min(xs) >= max(ys) - min(ys) else "y"
            ids.sort(key=lambda k: self.parts[k][axis], reverse=axis == "y")
            step = (
                up((max(xs) - min(xs)) / (len(ids) - 1))
                if axis == "x"
                else up((max(ys) - min(ys)) / (len(ids) - 1))
            )
            self.channels.append(
                {
                    "ids": ids,
                    "zone": self.zone,
                    "columns": len(ids) if axis == "x" else 1,
                    "step": [step, step],
                }
            )
        return self.plan()


def _bank_pitch(d, roles, net):
    widths = []
    for role in roles:
        symbol = d.lib[d.refs[d.roles[role]]]
        b = symbol["bbox"]
        axis = "Y" if (d.orient(role, net, 90) - symbol["rotation"]) % 180 else "X"
        widths.append(b["max" + axis] - b["min" + axis])
    return max(d.pitch, up(max(widths, default=0) + 30))


def _classify_power_extras(d, c, extras, high, low, sw, g):
    """Partition auxiliary power-stage parts by topology without chip-specific rules."""
    bootstraps, catches, rem = [], [], []
    core_nets = d.networks(c)
    for r in extras:
        nets = d.networks(r)
        if sw in nets:
            other = d.other(r, sw)
            if other == g and d.card_kind(r) == "diode":
                catches.append(r)
                continue
            if other not in {high, low, g} and other in core_nets:
                bootstraps.append((r, other))
                continue
        rem.append(r)

    # Detect 2-hop series chains from a core pin to ground (e.g. COMP series RC).
    series_gnd = defaultdict(list)
    used = set()
    by_mid = defaultdict(list)
    for r in rem:
        for n in d.networks(r):
            if n not in core_nets and n not in {high, low, g}:
                by_mid[n].append(r)
    for mid_net, pair in by_mid.items():
        if len(pair) != 2 or any(r in used for r in pair):
            continue
        r_a, r_b = pair
        end_a, end_b = d.other(r_a, mid_net), d.other(r_b, mid_net)
        if end_a in core_nets and end_a not in {high, low, g} and end_b == g:
            series_gnd[end_a].append((r_a, r_b))
            used.update((r_a, r_b))
        elif end_b in core_nets and end_b not in {high, low, g} and end_a == g:
            series_gnd[end_b].append((r_b, r_a))
            used.update((r_a, r_b))

    hi_by, gnd_by, lo_by = defaultdict(list), defaultdict(list), defaultdict(list)
    for r in rem:
        if r in used:
            continue
        nets = d.networks(r)
        core_side = [n for n in nets if n in core_nets and n not in {high, low, g}]
        if len(core_side) != 1:
            raise ValueError(("unsupported power auxiliary", r, sorted(nets)))
        pnet = core_side[0]
        rail = d.other(r, pnet)
        if rail == high:
            hi_by[pnet].append(r)
        elif rail == g:
            gnd_by[pnet].append(r)
        elif rail == low:
            lo_by[pnet].append(r)
        else:
            raise ValueError(("unsupported power auxiliary rail", r, rail))
    return bootstraps, catches, hi_by, gnd_by, series_gnd, lo_by


def _route_pin_bus(d, pins, net, side_angle, bus_x, target_pt, cx0, cy0, cx1, cy1, pad):
    """Collect single or multi-pin terminals on a core IC onto one orthogonal bus without crossing the body."""
    same = [p for p in pins if d.direction(p) == side_angle]
    other = [p for p in pins if d.direction(p) != side_angle]
    ys = [d.pos(p)[1] for p in same]
    if target_pt is not None:
        ys.append(target_pt[1])
    if same:
        for p in same:
            d.path(p, (bus_x, d.pos(p)[1]), net=net)
        if len(ys) > 1:
            d.path((bus_x, min(ys)), (bus_x, max(ys)), net=net)
    for idx, p in enumerate(other):
        px, py = d.pos(p)
        ang = d.direction(p)
        if ang == 90:
            y_hi = tick(cy1) + pad * (idx + 1)
            d.path(p, (px, y_hi), (bus_x, y_hi), (bus_x, target_pt[1]), net=net)
        elif ang == 270:
            y_lo = tick(cy0) - pad * (idx + 1)
            d.path(p, (px, y_lo), (bus_x, y_lo), (bus_x, target_pt[1]), net=net)
        else:
            esc_x = (tick(cx1) if ang == 0 else tick(cx0)) + (pad if ang == 0 else -pad) * (idx + 1)
            y_hop = tick(cy1) + pad * (idx + 1)
            d.path(p, (esc_x, py), (esc_x, y_hop), (bus_x, y_hop), (bus_x, target_pt[1]), net=net)
    if target_pt is not None and (bus_x, target_pt[1]) != target_pt:
        d.path((bus_x, target_pt[1]), target_pt, net=net)
    d.require(*pins)


def power_train(d):
    """Series power flow with multi-pin VIN/SW/GND folding, bootstrap, catch diode, feedback & aux networks."""
    c = d.core
    high, core, *rest = d.policy["mainPath"]
    low = rest.pop()
    g = d.common
    fb = d.policy["feedback"]
    pin = fb["sense"]
    if core != c or not rest:
        raise ValueError("power path")
    srcs = d.terminals(c, high)
    (sw,) = d.networks(rest[0]) & d.networks(c)
    outs = d.terminals(c, sw)
    gnds = d.terminals(c, g)
    a = d.orient_core(c, [(p, 180) for p in srcs] + [(p, 0) for p in outs])
    d.put(c, 0, 0, a)
    cx0, cy0, cx1, cy1 = d.parts[d.roles[c]]["bbox"]
    src = next((p for p in srcs if d.direction(p) == 180), srcs[0])
    out = next((p for p in outs if d.direction(p) == 0), outs[0])
    left, y = d.pos(src)
    right, Y = d.pos(out)
    pad = d.pad
    input_roles, output_roles = [
        next(k for k in d.policy["parallelGroups"] if net in d.networks(k[0])) for net in (high, low)
    ]
    pitch = max(
        d.pitch,
        _bank_pitch(d, input_roles, high),
        _bank_pitch(d, output_roles, low),
        _bank_pitch(d, fb["upper"], low),
    )
    stack = fb["upper"] + fb["lower"]
    tier = up(max(d.span(r) for r in stack) + 2 * pad + 5)
    touches = set([c] + input_roles + output_roles + rest + stack)
    extras = [r for r in d.roles if r not in touches]
    bootstraps, catches, hi_by, gnd_by, series_gnd, lo_by = _classify_power_extras(
        d, c, extras, high, low, sw, g
    )

    if (
        len(srcs) == 1
        and len(outs) == 1
        and len(gnds) == 1
        and not bootstraps
        and not catches
        and not gnd_by
        and not series_gnd
        and not lo_by
    ):
        pitch = d.pitch
        mid = min(y, Y) - tier
        bottom = mid - tier
        x = left - 2 * pad - pitch * len(input_roles)
        bank = d.parallel_bank(input_roles, high, g, x, tick((y + bottom) / 2), pitch, y, bottom)
        d.flag(high, (x, y))
        d.flag(g, (x, bottom), length=5)
        d.path((bank, y), src)
        d.require(src, *[d.terminal(r, high) for r in input_roles])
        ix = right + pitch + 2 * pad
        prev = d.series_chain(out, rest, None, ix, pitch + pad)
        first = d.pos(prev)[0] + pitch - pad
        ux = first + pitch * len(fb["upper"])
        if (d.variation // 2) % 2:
            ux = first
            first += pitch * len(output_roles)
        d.feedback_loop(pin, fb["upper"], fb["lower"][0], low, g, first, Y, mid, bottom, pitch)
        last = d.parallel_bank(output_roles, low, g, ux, tick((Y + bottom) / 2), pitch, Y, bottom)
        end = max(last, first + (len(fb["upper"]) - 1) * pitch)
        d.path(prev, (end, Y))
        d.path((x, bottom), (end, bottom), net=g)
        d.require(prev, *[d.terminal(r, low) for r in output_roles])
        d.flag(low, (end, Y))
        ref = gnds[0]
        rx, ry = d.pos(ref)
        d.path(ref, (rx + pad * 3, ry), (rx + pad * 3, bottom))
        for r in extras:
            n = d.other(r, high)
            en = d.terminal(c, n)
            ex, ey = d.pos(en)
            py = mid + pad
            d.bias(r, high, 0, py, 180)
            d.path(en, (ex + pad, ey), (ex + pad, py), d.terminal(r, n))
            d.path(d.terminal(r, high), (left - 3 * pad, py), (left - 3 * pad, y))
        return

    aux_nets = sorted(set(hi_by) | set(gnd_by) | set(series_gnd))
    extra_drop = 15 if series_gnd else 0
    mid = min(min(y, Y) - tier - extra_drop, tick(cy0) - 2 * pad - 10)
    bottom = mid - tier

    # Reserve left-side lanes and auxiliary columns before placing the input cap bank.
    src_bus_x = left - pad if len(srcs) > 1 or d.direction(src) != 180 else left
    left_lanes = len(aux_nets) + len(lo_by) + (1 if any(d.direction(p) == 180 for p in gnds) else 0)
    col_specs = []
    for pnet in aux_nets:
        his = list(hi_by.get(pnet, ()))
        gnds_a = list(gnd_by.get(pnet, ()))
        sers = list(series_gnd.get(pnet, ()))
        for r_hi in his:
            r_lo = gnds_a.pop(0) if gnds_a else None
            col_specs.append(("divider" if r_lo else "hi_only", pnet, r_hi, r_lo))
        for r_top, r_bot in sers:
            col_specs.append(("series_gnd", pnet, r_top, r_bot))
        for r_lo in gnds_a:
            col_specs.append(("gnd_only", pnet, None, r_lo))
    for pnet in sorted(lo_by):
        for r_lo in lo_by[pnet]:
            col_specs.append(("lo_pull", pnet, r_lo, None))

    lane_pad = (left_lanes + 1) * 10 + pad
    first_col_x = src_bus_x - lane_pad - pitch // 2
    leftmost_aux_x = first_col_x - max(0, len(col_specs) - 1) * pitch
    x = (
        (leftmost_aux_x - pitch * len(input_roles))
        if col_specs
        else (src_bus_x - 2 * pad - pitch * len(input_roles))
    )

    bank = d.parallel_bank(input_roles, high, g, x, tick((y + bottom) / 2), pitch, y, bottom)
    d.flag(high, (x, y))
    d.flag(g, (x, bottom), length=5)
    if len(srcs) == 1 and d.direction(src) == 180:
        d.path((bank, y), src)
        d.require(src, *[d.terminal(r, high) for r in input_roles])
    else:
        _route_pin_bus(d, srcs, high, 180, src_bus_x, (bank, y), cx0, cy0, cx1, cy1, pad)
        d.require(*srcs, *[d.terminal(r, high) for r in input_roles])

    # Place right-side SW bus, optional bootstrap caps above IC, and optional catch diode(s) before inductor.
    fb_x = d.pos(pin)[0] + (20 if d.direction(pin) == 0 else 0)
    sw_bus_x = right + (30 if fb_x == right + 20 else 20) if len(outs) > 1 or d.direction(out) != 0 else right
    if len(outs) > 1 or d.direction(out) != 0:
        _route_pin_bus(d, outs, sw, 0, sw_bus_x, (sw_bus_x, Y), cx0, cy0, cx1, cy1, pad)

    sw_cursor = sw_bus_x
    bst_top = tick(cy1) + 2 * pad + 15
    for idx, (r_bst, bst_net) in enumerate(bootstraps):
        bst_pin = d.terminal(c, bst_net)
        bx_p, by_p = d.pos(bst_pin)
        bdir = d.direction(bst_pin)
        bst_y = bst_top + idx * pitch
        if bdir == 0:
            bst_lane_x = right + pad + idx * 10
            if bst_lane_x == fb_x:
                bst_lane_x += 10
            bst_cx = max(bst_lane_x + pitch // 2 + pad, sw_cursor + pad + 15)
            d.put(r_bst, bst_cx, bst_y, d.orient(r_bst, sw, 0))
            t_bst, t_sw = d.terminal(r_bst, bst_net), d.terminal(r_bst, sw)
            d.path(bst_pin, (bst_lane_x, by_p), (bst_lane_x, bst_y), t_bst)
        elif bdir == 180:
            bst_lane_x = src_bus_x - (left_lanes + idx + 2) * 10
            bst_cx = tick((cx0 + cx1) / 2)
            d.put(r_bst, bst_cx, bst_y, d.orient(r_bst, sw, 0))
            t_bst, t_sw = d.terminal(r_bst, bst_net), d.terminal(r_bst, sw)
            d.path(bst_pin, (bst_lane_x, by_p), (bst_lane_x, bst_y), t_bst)
        else:
            bst_cx = max(bx_p + pitch // 2 + pad, tick((cx0 + cx1) / 2))
            d.put(r_bst, bst_cx, bst_y, d.orient(r_bst, sw, 0))
            t_bst, t_sw = d.terminal(r_bst, bst_net), d.terminal(r_bst, sw)
            d.path(bst_pin, (bx_p, bst_y), t_bst)
        sw_tap_x = max(d.pos(t_sw)[0] + pad, sw_cursor + pad)
        d.path(t_sw, (sw_tap_x, bst_y), (sw_tap_x, Y), net=sw)
        d.require(out, t_sw)
        d.require(bst_pin, t_bst)
        sw_cursor = sw_tap_x

    for r_cat in catches:
        catch_x = sw_cursor + pitch
        catch_y = tick((Y + mid) / 2)
        d.put(r_cat, catch_x, catch_y, d.orient(r_cat, sw, 90))
        d.path(d.terminal(r_cat, sw), (catch_x, Y), net=sw)
        d.path(d.terminal(r_cat, g), (catch_x, bottom), net=g)
        d.require(out, d.terminal(r_cat, sw))
        sw_cursor = catch_x

    ix = sw_cursor + pitch + 2 * pad
    if len(outs) == 1 and d.direction(out) == 0:
        prev = d.series_chain(out, rest, None, ix, pitch + pad)
    else:
        d.put(rest[0], ix, Y, d.orient(rest[0], sw, 180))
        d.path((sw_bus_x, Y), d.terminal(rest[0], sw), net=sw)
        d.require(*outs, d.terminal(rest[0], sw))
        prev = next(
            rest[0] + "." + p["pinNumber"]
            for p in d.lib[d.refs[d.roles[rest[0]]]]["pins"]
            if d.net(rest[0] + "." + p["pinNumber"]) != sw
        )
        if len(rest) > 1:
            prev = d.series_chain(prev, rest[1:], None, ix + pitch + pad, pitch + pad)

    first = d.pos(prev)[0] + pitch - pad
    ux = first + pitch * len(fb["upper"])
    if (d.variation // 2) % 2:
        ux = first
        first += pitch * len(output_roles)
    d.feedback_loop(pin, fb["upper"], fb["lower"][0], low, g, first, Y, mid, bottom, pitch)
    last = d.parallel_bank(output_roles, low, g, ux, tick((Y + bottom) / 2), pitch, Y, bottom)
    end = max(last, first + (len(fb["upper"]) - 1) * pitch)
    d.path(prev, (end, Y))
    d.path((x, bottom), (end, bottom), net=g)
    d.require(prev, *[d.terminal(r, low) for r in output_roles], *[d.terminal(r, low) for r in fb["upper"]])
    d.flag(low, (end, Y))

    # Connect all GND/EP pins of core IC cleanly to the bottom ground rail without crossing body or FB lane.
    right_gnds = [p for p in gnds if d.direction(p) == 0]
    left_gnds = [p for p in gnds if d.direction(p) == 180]
    other_gnds = [p for p in gnds if d.direction(p) not in (0, 180)]
    rgx = None
    if right_gnds:
        rgx = max(d.pos(p)[0] for p in right_gnds) + (pad if max(d.pos(p)[0] for p in right_gnds) + pad != fb_x else pad + 10)
        for p in right_gnds:
            d.path(p, (rgx, d.pos(p)[1]), net=g)
        d.path((rgx, max(d.pos(p)[1] for p in right_gnds)), (rgx, bottom), net=g)
    if left_gnds:
        lgx = src_bus_x - 10
        for p in left_gnds:
            d.path(p, (lgx, d.pos(p)[1]), net=g)
        d.path((lgx, max(d.pos(p)[1] for p in left_gnds)), (lgx, bottom), net=g)
    for p in other_gnds:
        gx, gy = d.pos(p)
        if d.direction(p) == 270:
            d.path(p, (gx, bottom), net=g)
        else:
            hop_y = tick(cy1) + pad
            hop_x = right + pad * 3
            d.path(p, (gx, hop_y), (hop_x, hop_y), (hop_x, bottom), net=g)
    d.require(*gnds)

    # Place left-corridor auxiliary networks (EN divider/pull-up, SS, COMP RC/shunt, PG pull-up).
    pin_taps = defaultdict(list)
    upper_y = tick((y + mid) / 2)
    lower_y = tick((mid + bottom) / 2)
    for idx, (kind, pnet, r_top, r_bot) in enumerate(col_specs):
        col_x = first_col_x - idx * pitch
        if kind == "divider":
            d.put(r_top, col_x, upper_y, d.orient(r_top, high, 90))
            d.put(r_bot, col_x, lower_y, d.orient(r_bot, pnet, 90))
            d.path(d.terminal(r_top, high), (col_x, y), net=high)
            d.path(d.terminal(r_top, pnet), d.terminal(r_bot, pnet), net=pnet)
            d.path(d.terminal(r_bot, g), (col_x, bottom), net=g)
            pin_taps[pnet].append((col_x, tick((d.pos(d.terminal(r_top, pnet))[1] + d.pos(d.terminal(r_bot, pnet))[1]) / 2), d.terminal(r_top, pnet)))
            d.require(d.terminal(r_top, pnet), d.terminal(r_bot, pnet))
        elif kind == "hi_only":
            d.put(r_top, col_x, upper_y, d.orient(r_top, high, 90))
            d.path(d.terminal(r_top, high), (col_x, y), net=high)
            t_p = d.terminal(r_top, pnet)
            pin_taps[pnet].append((col_x, d.pos(t_p)[1] - 5, t_p))
        elif kind == "series_gnd":
            d.put(r_top, col_x, upper_y, d.orient(r_top, pnet, 90))
            mid_net = d.other(r_top, pnet)
            d.put(r_bot, col_x, lower_y, d.orient(r_bot, mid_net, 90))
            d.path(d.terminal(r_top, mid_net), d.terminal(r_bot, mid_net), net=mid_net)
            d.path(d.terminal(r_bot, g), (col_x, bottom), net=g)
            d.require(d.terminal(r_top, mid_net), d.terminal(r_bot, mid_net))
            t_p = d.terminal(r_top, pnet)
            pin_taps[pnet].append((col_x, d.pos(t_p)[1] + 5, t_p))
        elif kind == "gnd_only":
            d.put(r_bot, col_x, lower_y, d.orient(r_bot, pnet, 90))
            d.path(d.terminal(r_bot, g), (col_x, bottom), net=g)
            t_p = d.terminal(r_bot, pnet)
            pin_taps[pnet].append((col_x, d.pos(t_p)[1] + 5, t_p))
        elif kind == "lo_pull":
            pg_y = max(y, tick(cy1)) + tier // 2 + pad
            d.put(r_top, col_x, pg_y, d.orient(r_top, low, 90))
            d.flag(low, d.terminal(r_top, low), 90, 10)
            d.island(low, "辅助上拉支路就近立输出电源旗标")
            t_p = d.terminal(r_top, pnet)
            pin_taps[pnet].append((col_x, d.pos(t_p)[1] - 5, t_p))

    lane_start = src_bus_x - (20 if left_gnds else 10)
    used_y = {y, Y, mid, bottom} | {d.pos(p)[1] for p in d.pinmap[c]}
    interfaces = set(d.spec["intent"].get("interfaces", ()))
    right_escape_x = max([sw_bus_x, fb_x] + ([rgx] if rgx is not None else []))
    for j, pnet in enumerate(sorted(pin_taps)):
        p_ic = d.terminal(c, pnet)
        px, py = d.pos(p_ic)
        pdir = d.direction(p_ic)
        lane_x = lane_start - j * 10
        taps = pin_taps[pnet]
        # Pick a clean horizontal routing level for this net that avoids rails and part bodies.
        if pnet in series_gnd:
            tap_y = max(t[1] for t in taps)
            while tap_y in used_y or tap_y >= y - 5:
                tap_y += 5
            if tap_y >= y - 5:
                tap_y = y - 10 - j * 5
        elif pnet in lo_by:
            tap_y = min(t[1] for t in taps)
            while tap_y in used_y or tap_y <= y + 5:
                tap_y -= 5
        else:
            tap_y = mid + 10 + j * 10
            while tap_y in used_y or tap_y >= tick(cy0) - 5:
                tap_y -= 5
        used_y.add(tap_y)
        min_tx = min(t[0] for t in taps)
        if pdir == 180:
            d.path(p_ic, (lane_x, py), (lane_x, tap_y), (min_tx, tap_y), net=pnet)
        elif pdir == 0:
            r_lane = right_escape_x + 10 + j * 10
            hop_y = mid - 10 - j * 10 if tap_y < y else max(bst_top + len(bootstraps) * pitch, tap_y)
            d.path(p_ic, (r_lane, py), (r_lane, hop_y), (lane_x, hop_y), (lane_x, tap_y), (min_tx, tap_y), net=pnet)
        else:
            d.path(p_ic, (px, tap_y), (min_tx, tap_y), net=pnet)
        for tx, _, term in taps:
            d.path((tx, tap_y), term, net=pnet)
            d.require(p_ic, term)
        if not pnet.startswith("$") and pnet in interfaces:
            d.port((min_tx, tap_y), 180, pnet)


def receptacle(d):
    """Coalesce opposed returns and concentric duplicate pins outside the breakout corridor."""
    c = d.core
    g = d.common
    power = d.policy["mainPath"][0]
    legs = [r for r in d.roles if r != c]
    nets = {r: next(iter((d.networks(r) & d.networks(c)) - {g, power})) for r in legs}
    a = d.orient_core(c, [(p, 0) for n in nets.values() for p in d.terminals(c, n)])
    d.put(c, 0, 0, a)
    pad = d.pad
    b = d.symbol(c, a)[0]
    xp = max(d.pos(p)[0] for p in d.pinmap[c])
    xm = min(d.pos(p)[0] for p in d.pinmap[c])
    shell = [p for p in d.terminals(c, g) if d.direction(p) == 180]
    ground = [p for p in d.terminals(c, g) if d.direction(p) == 0]
    supplies = d.terminals(c, power)
    loops = [(g, ground), (power, supplies)]
    for j, (n, pins) in enumerate(loops):
        top, bot = sorted(pins, key=lambda p: -d.pos(p)[1])
        edge = xp + pad * (j + 2)
        # A sideways return flag occupies 29 raw to the far edge of its caption.
        outer = min(xm - pad * 2, -up(5 + 29 + 2 - b[0])) - j * pad
        y = up(b[3]) + 20 + j * pad
        low = -up(-b[1]) - 20 - j * pad
        d.path(
            top,
            (edge, d.pos(top)[1]),
            (edge, y),
            (outer, y),
            (outer, low),
            (edge, low),
            (edge, d.pos(bot)[1]),
            bot,
        )
        d.require(*pins)
        if n == power:
            d.flag(n, (edge, y), 0, 10)
        if n == g:
            for p in shell:
                d.path(p, (outer, d.pos(p)[1]))
            d.flag(n, (outer, 0), 0, 5)
    split = sorted(
        legs,
        key=lambda r: -sum(d.pos(p)[1] for p in d.terminals(c, nets[r])) / len(d.terminals(c, nets[r])),
    )
    x = xp + pad * 5 + d.pitch
    earth = []
    pitch = up(max(30, 2 * abs(d.pos(d.terminals(c, nets[split[0]])[0])[1]) / (len(legs) - 1)))
    for i, r in enumerate(split):
        n = nets[r]
        ends = d.terminals(c, n)
        level = tick((len(legs) - 1 - 2 * i) * pitch / 2)
        d.bias(r, n, x, level, 180)
        # Opposite-extreme taps keep the unavoidable crossed signal pair open at X.
        bus = xp + pad * 4 + 5 * (i % 2)
        if len(ends) > 1:
            join = d.pos(
                max(ends, key=lambda p: d.pos(p)[1]) if level > 0 else min(ends, key=lambda p: d.pos(p)[1])
            )[1]
            d.shared_rail(ends, "y", bus)
            d.path((bus, join), (bus, level), d.terminal(r, n))
        else:
            p = ends[0]
            d.path(p, (bus, d.pos(p)[1]), (bus, level), d.terminal(r, n))
        d.require(*ends, d.terminal(r, n))
        tail = d.terminal(r, d.other(r, n))
        if d.net(tail) == g:
            earth.append(tail)
        else:
            d.port(tail, length=d.pitch)
    if earth:
        rail = x + d.pitch * 2
        d.shared_rail(earth, "y", rail)
        d.flag(g, (rail, min(d.pos(p)[1] for p in earth)))
        d.island(g, "屏蔽回流与下拉阵列隔着数据线，阵列共用外侧回流。")


def fan_bank(d):
    """Order pull taps along the escape edge, stair-step the signal buses."""
    core = d.core
    roles = list(d.policy["channels"][0])
    signal = {r: next(iter(d.networks(r) & d.networks(core))) for r in roles}
    src = {r: d.terminal(core, n) for r, n in signal.items()}
    power = d.other(roles[0], signal[roles[0]])
    a = d.orient_core(core, [(p, 0) for p in src.values()])
    d.put(core, 0, 0, a)
    roles.sort(key=lambda r: -d.pos(src[r])[1])
    gap = d.pad
    space = max(20, up(max(d.span(r) for r in roles) / 2))
    start = max(d.pos(p)[0] for p in src.values())
    x = start + gap * (len(roles) + 1) + d.pitch
    row = max(d.pos(p)[1] for p in src.values()) + space
    for i, r in enumerate(roles):
        px = x + d.pitch * i
        d.bias(r, power, px, row)
        p = src[r]
        level = d.pos(src[roles[0]])[1] - gap - i * space
        bend = start + gap * (len(roles) - i)
        d.path(p, (bend, d.pos(p)[1]), (bend, level), (px, level), d.terminal(r, signal[r]))
        d.port((px, level), 0, signal[r], d.pitch - 10)
    high = row + space + gap
    d.shared_rail([d.terminal(r, power) for r in roles], "x", high)
    d.flag(power, (x, high), 180, 10)
    terminals = d.terminals(core, d.common)
    # The common terminal can share the shield return without a second flag.
    points = [move(d.pos(p), d.direction(p), gap) for p in terminals]
    left = -up(-d.symbol(core, a)[0][0]) - gap * 2
    for p, t in zip(terminals, points):
        if d.direction(p) % 180:
            d.path(p, t, (left, t[1]))
        elif d.direction(p) == 0:
            y = max(q[1] for q in points)
            d.path(p, t, (t[0], y), (left, y))
        else:
            d.path(p, (left, t[1]))
    d.path((left, min(p[1] for p in points)), (left, max(p[1] for p in points)), net=d.common)
    d.flag(d.common, (left, 0), 180, 5)


def switch_contacts(d, r, n, x, y, side):
    # Multi-contact switch, with the signal pair facing the controlling pin.
    both = d.terminals(r, n)
    if len(both) == 1:
        d.bias(r, n, x, y, 0 if side < 0 else 180)
        return d.terminal(r, n), d.terminal(r, d.common)
    angle = min(range(0, 360, 90), key=lambda a: sum(side * d.mapped(p, a)[0] for p in both))
    d.put(r, x, y, angle)
    result = []
    for target in [n, d.common]:
        pins = d.terminals(r, target)
        taps = [move(d.pos(p), d.direction(p), 10) for p in pins]
        for p, t in zip(pins, taps):
            d.path(p, t)
        col = taps[0][0] + (1 if taps[0][0] > x else -1) * 20
        d.shared_rail(taps, "y", col, net=target)
        d.require(*pins)
        result.append((col, y))
    return result


def controller(d):
    c = d.core
    roles = d.policy["owners"]
    g = d.common
    power = next(n for n in d.supplies if n in d.networks(c))
    supply = next(p for p in roles.values() if d.net(p) == power)
    groups = defaultdict(list)
    for r, p in roles.items():
        groups[p].append(r)
    a = d.orient_core(c, [(supply, 180)])
    d.put(c, 0, 0, a)
    pins = d.pinmap[c]
    exposed = [p for p in pins if p not in groups and d.net(p) != g]
    d.ports(exposed)
    pad = d.pad
    # Ground balls on adjacent edges form a short cap over the package.
    grounds = d.terminals(c, g)
    top = max(d.pos(p)[1] for p in grounds) + 10
    ends = []
    for p in grounds:
        t = move(d.pos(p), d.direction(p), 10)
        d.path(p, t, (t[0], top))
        ends.append((t[0], top))
    d.shared_rail(ends, "x", top, g)
    right = max(t[0] for t in ends)
    d.flag(g, (right, top), 0, 10)
    d.island(g, "顶侧接地引脚组与开关回流之间为核心本体及信号扇出。")
    _, high = d.pos(supply)
    branches = sorted((p for p in groups if p != supply), key=lambda p: d.direction(p) % 180)
    low = min(d.pos(p)[1] for p in pins) - 10
    bank_right = None
    for p in branches:
        parts = groups[p]
        n = d.net(p)
        px, py = d.pos(p)
        if d.direction(p) % 180:
            (r,) = parts
            tx = px - d.span(r)
            d.bias(r, n, tx, low, 0)
            d.path(p, (px, low), d.terminal(r, n))
            d.path(d.terminal(r, g), (bank_right, low))
            continue
        side = 1 if d.direction(p) == 0 else -1
        pull = next(r for r in parts if power in d.networks(r))
        shunts = sorted([r for r in parts if g in d.networks(r)], key=lambda r: len(d.pinmap[r]))
        # Reserve label space beside the adjacent port fan-out before sizing the RC column.
        length = max(
            [0] + [up(len(d.net(k)) * 10 + 10) for k in exposed if d.direction(k) == d.direction(p)]
        )
        col = px + side * (length + 2 * pad + 5)
        if side < 0:
            bank_right = col
        rail = high if side < 0 else py + d.span(pull) + 3 * pad
        center = rail - (d.span(pull) // 2 + 5)
        mid = min(py, center - d.span(pull) // 2 - 5)
        d.bias(pull, power, col, center)
        d.path(d.terminal(pull, power), (col, rail))
        d.path(p, (px + side * pad, py), (px + side * pad, mid), (col, mid), d.terminal(pull, n))
        if side > 0:
            d.flag(power, (col, rail), length=5)
            d.island(power, "核心另一侧的独立控制上拉，直连将跨越整个核心与顶部地线。")
        bottom = low if side < 0 else mid - d.span(pull) - 15
        sy = tick((bottom + mid) / 2) if len(shunts) > 1 else mid
        far = col
        for r in shunts:
            if len(d.pinmap[r]) > 2:
                spacing = up(d.span(r) + 20)
                tx = col + side * spacing
                src, dst = switch_contacts(d, r, n, tx, sy, side)
                d.path(src, (src[0], mid), (col, mid), net=n)
                d.path(dst, (dst[0], bottom), net=g)
                far = dst[0]
            else:
                d.bias(r, n, col, sy)
                d.path(d.terminal(r, n), (col, mid))
                d.path(d.terminal(r, g), (col, bottom))
        if side > 0:
            d.flag(g, (far, bottom), length=0)
        else:
            d.path((col, bottom), (far, bottom), net=g)
            caps = groups[supply]
            left = min(far, col - (len(caps) - 1) * d.pitch - 15)
            bank_low = high - max(d.span(r) for r in caps) - 2 * pad
            d.pin_decoupling([supply], caps, g, left, tick((high + bank_low) / 2), d.pitch, high, bank_low)
            d.flag(power, (left, high))
            d.path((left, bank_low), (left, bottom), net=g)
            d.flag(g, (left, bottom), 180, 10)


def coupled(d):
    """Linked cores. Keep supply branches and pull-ups outside the inter-chip signal corridor."""
    c, b = d.policy["core"]
    g = d.common
    power = next(n for n in d.supplies if n in d.networks(c))
    bus = sorted((d.networks(c) & d.networks(b)) - {g, power}, key=lambda n: d.terminals(c, n)[0])
    pairs = [(d.terminal(c, n), d.terminal(b, n)) for n in bus]
    angles = []
    for a, h in product((0, 180), repeat=2):
        loss = sum((d.mapped(p, a)[2] != 0) + (d.mapped(q, h)[2] != 180) for p, q in pairs)
        angles.append((loss, int(a != 0) + int(h != 0), a, h))
    _, _, a, h = sorted(angles)[(d.variation // 2) % 2]
    d.put(c, 0, 0, a)
    gap = d.pad
    p, q = min(pairs, key=lambda pair: (d.direction(pair[0]) != 0, d.mapped(pair[1], h)[2] != 180))
    extra = sum(d.pitch for p in list(d.policy["owners"].values()) if p.split(".")[0] == c) - d.pitch
    x = up(d.symbol(c, a)[0][2] - d.symbol(b, h)[0][0]) + d.pitch + gap * 3 + max(0, extra)
    y = d.pos(p)[1] - d.mapped(q, h)[1]
    d.put(b, x, y, h)
    left = min(d.pos(k)[0] for k in d.pinmap[c])
    high = max(d.pos(k)[1] for core in [c, b] for k in d.pinmap[core]) + d.pitch - 5
    lowest = min(d.pos(k)[1] for core in [c, b] for k in d.pinmap[core])
    low = lowest - d.pitch - gap * 3
    owners = d.policy["owners"]
    taps = []
    ground = []
    groups = defaultdict(list)
    for r, k in owners.items():
        groups[k].append(r)
    for k, group in groups.items():
        owner = k.rsplit(".", 1)[0]
        pp = d.terminals(owner, power)
        gg = d.terminals(owner, g)
        side = 1 if d.direction(k) == 0 else -1
        xp, yp = d.pos(k)
        trunk = xp + side * gap * 2
        pos = trunk + side * (gap + 10)
        row = lowest - d.pitch + gap
        d.shared_rail(pp, "y", trunk)
        first = pos
        for i, r in enumerate(group):
            pos = first + i * side * d.pitch
            d.bias(r, power, pos, row)
            if not i:
                d.path(k, (pos, yp), d.terminal(r, power))
                d.path((pos, yp), (pos, high), net=power)
                taps.append((pos, high))
            else:
                d.path((first, yp), (pos, yp), d.terminal(r, power))
            earth = d.terminal(r, g)
            d.path(earth, (pos, low))
            ground.append((pos, low))
        sx, sy = d.pos(gg[0])
        col = sx + (1 if d.direction(gg[0]) == 0 else -1) * gap
        d.shared_rail(gg, "y", col)
        gx = pos + side * d.pitch if (sx - xp) == 0 else col
        d.path((col, sy), (gx, sy), (gx, low), net=g)
        ground.append((gx, low))
    pull = d.policy["channels"][0]
    signals = [(r, d.terminal(c, d.other(r, power))) for r in pull]
    signals.sort(key=lambda rp: (d.direction(rp[1]) != 180, -d.pos(rp[1])[1]))
    for i, (r, p) in enumerate(signals):
        pos = left - gap * 2 - (len(signals) - i) * d.pitch
        d.bias(r, power, pos, high - d.pitch // 2 - gap)
        t = d.terminal(r, power)
        d.path(t, (pos, high))
        taps.append((pos, high))
        n = d.net(p)
        end = d.terminal(r, n)
        level = min(d.pos(end)[1] - 10, d.pos(p)[1]) if i == 0 else low + gap * 2
        d.path(end, (pos, level))
        d.port((pos, level), 180, n)
        if d.direction(p) == 0 and level < lowest:
            sx, sy = d.pos(p)
            d.path(p, (sx + gap, sy), (sx + gap, level), (pos, level))
        else:
            connect_tree(d, n, [p], [(pos, level)])
        d.require(p, end)
    d.shared_rail(taps, "x", high, power)
    d.shared_rail(ground, "x", low, g)
    d.flag(power, min(taps), length=10)
    d.flag(g, ground[0], length=5)
    d.reserved.extend(grow(d.parts[d.roles[r]]["bbox"], 7) for r in (c, b))
    for p, q in pairs:
        connect_tree(d, d.net(p), [p, q], cross=3 + d.variation * 3)
    d.require(*[t for core in [c, b] for t in d.terminals(core, power)])
    d.require(*[t for core in [c, b] for t in d.terminals(core, g)])


def solve_zone(d):
    info = d.policy
    if info.get("hbridge"):
        from power_bridge import draw_h_bridge

        draw_h_bridge(d)
    elif info.get("analogChain"):
        from analog_chain import draw_analog_chain

        draw_analog_chain(d)
    elif info.get("channelArray"):
        from channel_array import draw_channel_array

        draw_channel_array(d)
    elif info.get("bridge"):
        from power_bridge import draw_half_bridge

        draw_half_bridge(d)
    elif info.get("ldo"):
        from power_ldo import draw_power_ldo

        draw_power_ldo(d)
    elif info.get("fanout"):
        from fanout_zone import fanout_ic

        fanout_ic(d)
    elif info.get("series_parallel"):
        from series_parallel import draw_parallel_branches, draw_series_chain, draw_sp_cascade

        sp = info["series_parallel"]
        if sp["kind"] == "series":
            draw_series_chain(d, sp)
        elif sp["kind"] == "sp_cascade":
            draw_sp_cascade(d, sp)
        else:
            draw_parallel_branches(d, sp)
    elif info.get("stages"):
        from structures import stage_layout

        stage_layout(d)
    elif not info["core"]:
        # A complete two-terminal bank may also have a different midpoint per column.
        families = branch_families(d.spec, d.zone, d.pinOwners)
        complete = [g for g in families if {r for leg in g["branches"] for r in leg} == set(d.roles)]
        if len(complete) != 1:
            raise ValueError("ambiguous passive bank, separate the ownership groups")
        group = complete[0]
        roles = list(d.roles)
        if d.variation >= 2:
            group["branches"].reverse()
        midpoints = [d.other(leg[0], group["high"]) for leg in group["branches"] if len(leg) > 1]
        pitch = max([d.pitch] + [up(len(n) * 10 + 25) for n in midpoints])
        span = up(max(d.span(r) for r in roles) + d.pad * 3) * max(map(len, group["branches"]))
        place_branches(d, group, 0, span, 0, pitch)
    elif info.get("switch"):
        low_side_load(d)
    elif info.get("feedback"):
        power_train(d)
    elif len(info["core"]) == 2:
        coupled(d)
    elif info.get("mainPath"):
        receptacle(d)
    elif info.get("owners"):
        controller(d)
    elif info.get("channels"):
        fan_bank(d)
    else:
        raise ValueError(("unsupported group", d.zone))
    return d.finish()


def low_side_load(d):
    """Place a switched peripheral from its load, shunt and control nets.
    Three-terminal drive symbols are oriented by their measured terminal directions.
    """
    c = d.core
    drive = d.policy["switch"]
    ctrl, feed, base, down = [drive[k] for k in ("device", "supplySeries", "controlSeries", "pullDown")]
    g = d.common
    power = next(n for n in d.supplies if n in d.networks(c))
    (cap,) = d.policy["owners"]
    base_net = d.other(down, g)
    drive_net = d.other(base, base_net)
    load_net = d.other(feed, power)
    (sense,) = d.networks(ctrl) - {g, base_net}
    sink = d.terminal(ctrl, sense)
    ctl = d.terminal(ctrl, base_net)
    emitter = d.terminal(ctrl, g)
    signal = [p for p in d.pinmap[c] if d.net(p) in d.spec["intent"]["signals"]]
    exits = {d.mapped(p, 0)[2] for p in d.pinmap[c]}
    face = 0 if len(exits) == 1 and d.variation < 2 else 180
    angle = d.orient_core(c, [(p, face) for p in signal])
    d.put(c, 0, 0, angle)
    d.ports(signal)
    pins = [d.pos(p) for p in d.pinmap[c]]
    x1 = max(q[0] for q in pins)
    y0 = min(q[1] for q in pins)
    y1 = max(q[1] for q in pins)
    top = max(y1, up(d.symbol(c, angle)[0][3])) + d.pad * 3
    bottom = min(y0, -up(-d.symbol(c, angle)[0][1])) - d.pad * 3
    pitch = d.pitch
    # Reserve a column between the package and the drive for the local bypass.
    column = max(x1, up(d.symbol(c, angle)[0][2]), max([0] + [t[2] for t in d.reserved]))
    column = up(column) + pitch + d.pad
    supply_pin = d.terminal(c, power)
    cap_y = tick(min(top - pitch, max(0, d.pos(supply_pin)[1] - pitch)))
    d.bias(cap, power, column, cap_y)
    d.path(d.terminal(cap, power), (column, top))
    d.path(d.terminal(cap, g), (column, bottom))
    d.flag(power, (column, top), length=10)
    # Pick a pose with control entering the base and the load above the transistor.
    ta = d.orient_core(ctrl, [(ctl, 180), (sink, 90), (emitter, 270)])
    offset = d.mapped(ctl, ta)
    length = up(len(drive_net) * 10 + 10)
    bx = column + length + pitch
    cy = tick(min(0, bottom + pitch + d.span(down) + d.pad))
    tx = bx + pitch + d.pad * 2 - offset[0]
    d.put(ctrl, tx, cy - offset[1], ta)
    d.bias(base, drive_net, bx, cy, 180)
    d.port(d.terminal(base, drive_net), length=length)
    tap = bx + pitch
    d.bias(down, base_net, tap, cy - pitch + d.pad)
    d.path(d.terminal(base, base_net), ctl)
    d.path(d.terminal(down, base_net), (tap, cy))
    d.path(d.terminal(down, g), (tap, bottom))
    ex, ey = d.pos(emitter)
    if d.direction(emitter) == 270:
        d.path(emitter, (ex, bottom))
    else:
        t = move((ex, ey), d.direction(emitter), d.pad)
        d.path(emitter, t, (t[0], bottom))
        ex = t[0]
    d.path((column, bottom), (ex, bottom), net=g)
    d.flag(g, (ex, bottom), length=5)
    fx = column + pitch if d.variation < 2 else bx
    d.bias(feed, power, fx, top - d.span(feed) // 2 - d.pad)
    d.path(d.terminal(feed, power), (fx, top), (column, top))
    d.reserved.append(grow(d.parts[d.roles[c]]["bbox"], 6))
    d.reserved.append(grow(d.parts[d.roles[ctrl]]["bbox"], 4))

    def tie(p, q):
        if (
            d.direction(p) == 0
            and d.direction(q) % 180
            and (d.pos(p)[1] - d.pos(q)[1]) * (1 if d.direction(q) == 90 else -1) >= 5
        ):
            d.path(p, (d.pos(q)[0], d.pos(p)[1]), q)
            d.require(p, q)
        else:
            connect_tree(d, d.net(p), [p, q], cross=6)

    tie(d.terminal(c, load_net), d.terminal(feed, load_net))
    tie(d.terminal(c, sense), sink)
    connect_tree(
        d, power, d.terminals(c, power), list(cells((column, top), d.pos(d.terminal(cap, power)))), cross=6
    )
    targets = list(cells((column, bottom), (ex, bottom))) + list(
        cells((column, bottom), d.pos(d.terminal(cap, g)))
    )
    returns = d.terminals(c, g)
    if all(d.direction(p) == 0 for p in returns):
        tap = column - d.pad * 3
        d.shared_rail(returns, "y", tap)
        d.path((tap, d.pos(returns[0])[1]), (tap, bottom), (column, bottom), net=g)
    else:
        connect_tree(d, g, returns, targets, cross=6)
    d.require(d.terminal(ctrl, g), *d.terminals(c, g))
    d.require(d.terminal(down, base_net), ctl, d.terminal(base, base_net))
