"""Terminal-led small signal stages and symmetric emitter banks.

All positions below are relative to the stage spine. Passive and transistor
roles come from endpoint incidence, independent of member order and reference.
"""

from collections import defaultdict

from close_net import complete
from orthogonal import tick, up


def one(values, reason):
    values = list(values)
    if len(values) != 1:
        raise ValueError((reason, values))
    return values[0]


class Circuit:
    def __init__(self, d):
        self.d = d
        self.nodes = defaultdict(list)
        self.byname = {}
        for r in d.roles:
            self.byname[r] = {
                p["pinName"]: r + "." + p["pinNumber"] for p in d.lib[d.refs[d.roles[r]]]["pins"]
            }
            for n in d.networks(r):
                self.nodes[n].append(r)
        self.transistors = {r for r, t in self.byname.items() if set(t) == set("BCE")}
        self.pitch = max(50, up(max(d.span(r) for r in d.roles if len(d.pinmap[r]) == 2) + 10)) + 5 * (
            d.variation % 2
        )
        self.high, self.low = d.supplies
        self.g = d.common

    def pin(self, q, k):
        return self.byname[q][k]

    def n(self, q, k):
        return self.d.net(self.pin(q, k))

    def at(self, group, n):
        return [r for r in self.nodes[n] if r in group]

    def link(self, group, a, b):
        return one([r for r in self.at(group, a) if self.d.networks(r) == {a, b}], ("series", a, b))

    def pull(self, group, a, b, x, y):
        r = self.link(group, a, b)
        self.d.bias(r, a, x, y)
        return r

    def transistor(self, q, x, y, top="C", side=180):
        # Anchor the collector-emitter axis at x and the base lead at y.
        d = self.d
        b = self.pin(q, "B")
        t = self.pin(q, top)
        for flip in [False, True]:
            for a in range(0, 360, 90):

                def rel(p):
                    from layout import rotate

                    i, j, ang = d.mapped(p, 0)
                    return (*rotate(-i if flip else i, j, a), ((180 - ang if flip else ang) + a) % 360)

                if rel(t)[2] == 90 and rel(b)[2] == side:
                    d.put(q, x - rel(t)[0], y - rel(b)[1], a, flip)
                    return
        raise ValueError(("unresolved transistor orientation", q))

    def chain(self, group, start, end):
        """Extract a simple series run. Reject branch ambiguity."""
        d = self.d
        n = start
        remaining = set(group)
        out = []
        while n != end:
            r = one(self.at(remaining, n), ("ambiguous chain", n))
            out.append((r, n))
            remaining.remove(r)
            n = d.other(r, n)
        if remaining:
            raise ValueError(("unbound peripherals", remaining))
        return out

    def sink(self, group, q, x, y, bottom):
        d = self.d
        p = self.pitch
        self.transistor(q, x, y)
        base = self.n(q, "B")
        re = self.pull(group, self.n(q, "E"), self.low, x, tick((y + bottom - 15) / 2))
        feed = self.pull(group, base, self.g, x - 2 * p, y - 30)
        ground = d.terminal(feed, self.g)
        d.flag(self.g, ground, 270, 10)
        chain = self.chain(set(group) - {q, re, feed}, base, self.low)
        for j, (r, n) in enumerate(chain):
            d.bias(r, n, x - p, y - 30 - j * p)
        d.path(self.pin(q, "B"), (x - p, y), d.terminal(chain[0][0], base))
        d.path((x - p, y), (x - 2 * p, y), d.terminal(feed, base))

    def series(self, stage, dest, y):
        d = self.d
        p = self.pitch
        pot = stage["core"]
        ext = one(set(d.spec["intent"]["signals"]) & d.networks(pot), "input")
        start = one(d.networks(pot) - {ext, self.g}, "wiper")
        elements = set(stage["members"]) - {pot}
        grounded = set(self.at(elements, self.g))
        chain = self.chain(elements - grounded, start, d.net(dest))
        x = d.pos(dest)[0] - p * (len(chain) + 1)
        # Vertical control, wiper exits towards the following coupling chain.
        a = d.orient(pot, ext, 90)
        if d.mapped(d.terminal(pot, start), a)[2] == 180:
            d.put(pot, x, y, (a + 180) % 360, True)
        else:
            d.put(pot, x, y, a)
        d.boundary_connection(d.terminal(pot, ext), (0, 35), kind="net_port_in", rotation=270)
        d.flag(self.g, d.terminal(pot, self.g), length=15)
        for j, (r, n) in enumerate(chain):
            d.bias(r, n, x + p * (j + 1), y, 180)
        grounds = []
        for j, r in enumerate(
            sorted(
                grounded,
                key=lambda r: next(
                    i for i, (q, n) in enumerate(chain) if d.other(r, self.g) == d.other(q, n)
                ),
            )
        ):
            n = d.other(r, self.g)
            idx = next(i for i, (q, net) in enumerate(chain) if d.other(q, net) == n)
            d.bias(r, n, x + (idx + 1) * p + tick(p / 2), y - p)
            grounds.append(d.terminal(r, self.g))
        if grounds:
            level = y - 2 * p
            d.shared_rail(grounds, "x", level)
            d.flag(self.g, (d.pos(grounds[0])[0], level), length=5)

    def differential(self, stage, sense, y, rail, bottom):
        d = self.d
        p = self.pitch
        live = stage["core"]
        group = set(stage["members"])
        tail = self.n(live, "E")
        other = one((group & self.transistors) - {live} & set(self.nodes[tail]), "paired emitter")
        if self.pin(other, "B") != sense:
            raise ValueError("feedback return is not paired base")
        a = tick(p * 0.8)
        for q, x, ang in [(live, -a, 180), (other, a, 0)]:
            self.transistor(q, x, y, "C", ang)
            group.remove(
                self.pull(
                    group, self.high, self.n(q, "C"), x, rail - p // 2 - 10 if p % 10 == 0 else rail - 35
                )
            )
        d.shared_rail([self.pin(q, "E") for q in (live, other)], "x", y - p)
        group -= {live, other}
        sink = one(group & self.transistors, "tail sink")
        group.remove(self.pull(group, tail, self.n(sink, "C"), 0, 0))
        self.sink(group, sink, 0, bottom + 2 * p + 5, bottom)
        return self.pin(live, "B"), self.pin(live, "C")

    def bias(self, stage, source, x, top, lo, rail, bottom):
        p = self.pitch
        d = self.d
        group = set(stage["members"])
        q = stage["core"]
        if self.n(q, "B") != d.net(source):
            raise ValueError("gain input")
        y = top + p
        self.transistor(q, x, y, "E")
        high = self.n(q, "C")
        group.remove(q)
        load = self.pull(group, self.high, self.n(q, "E"), x, rail - 30)
        d.direct(self.pin(q, "E"), d.terminal(load, self.n(q, "E")))
        group.remove(load)
        x1 = x - p
        comp = self.pull(group, d.net(source), high, x1, tick((y + top) / 2))
        group.remove(comp)
        d.path(source, (d.pos(source)[0], y), self.pin(q, "B"))
        d.path(d.terminal(comp, d.net(source)), (x1, y))
        d.path(d.terminal(comp, high), (x1, top), (x, top), self.pin(q, "C"))
        servo = one([t for t in group & self.transistors if self.n(t, "C") == high], "bias multiplier")
        self.transistor(servo, x + p, tick((top + lo) / 2))
        low = self.n(servo, "E")
        ladder = one([r for r in group - self.transistors if len(d.pinmap[r]) == 3], "bias wiper")
        sense = self.n(servo, "B")
        above = one(
            [
                r
                for r in self.at(group, high)
                if r not in self.transistors and d.other(r, high) in d.networks(ladder)
            ],
            "wiper top",
        )
        upper = d.other(above, high)
        lower = one(d.networks(ladder) - {sense, upper}, "wiper bottom")
        below = self.link(group, lower, low)
        mid = tick((top + lo) / 2)
        d.bias(above, high, x, mid + p)
        d.bias(below, low, x, mid - p, 270)
        angle = d.orient(ladder, upper, 90)
        flip = d.mapped(d.terminal(ladder, sense), angle)[2] != 0
        d.put(ladder, x, mid, (angle + 180 * flip) % 360, flip)
        bypass = self.pull(group, high, low, x + 2 * p, mid)
        group -= {servo, ladder, above, below, bypass}
        sink = one(group & self.transistors, "sink")
        if self.n(sink, "C") != low:
            raise ValueError("bias sink return")
        self.sink(group, sink, x, bottom + 2 * p + 5, bottom)
        return high, low

    def followers(self, stage, start, x, rail, center, sign, out):
        d = self.d
        p = self.pitch
        group = set(stage["members"])
        active = group & self.transistors
        branches = []
        for q in active:
            if self.n(q, "C") != stage["supply"]:
                raise ValueError("collector supply")
            feed = self.link(group, d.net(start), self.n(q, "B"))
            load = self.link(group, self.n(q, "E"), out)
            branches.append((feed, q, load))
        if len(set(r for row in branches for r in row)) != len(group):
            raise ValueError("unmatched bank")
        # Symmetric legs are interchangeable. Respect agent channel order for ties.
        branches.sort(key=lambda t: stage["members"].index(t[1]))
        y = center + sign * (2 * p - 10)
        bus = y + sign * 35
        end = x
        for j, (feed, q, load) in enumerate(branches):
            end = x + (2 * p + 10) * j
            self.transistor(q, end, y, "C" if sign == 1 else "E")
            d.bias(feed, d.net(start), end - p, y, 180)
            d.bias(load, out, end, center + sign * 35, 270 if sign == 1 else 90)
            t = d.terminal(feed, d.net(start))
            turn = d.pos(t)[0] - 10
            d.path(t, (turn, y), (turn, bus))
            d.path(d.terminal(load, out), (end, center))
        d.path(start, (d.pos(start)[0], bus), (turn, bus))
        return end

    def driver(self, stage, topnet, botnet, x, top, lo):
        d = self.d
        group = stage["members"]
        p = self.pitch
        outputs = []
        for n, y, s in [(topnet, top, 1), (botnet, lo, -1)]:
            q = one((t for t in set(group) & self.transistors if self.n(t, "B") == n), "driver")
            self.transistor(q, x, y + s * (p + 15), "C" if s == 1 else "E")
            b = self.pin(q, "B")
            d.path(b, (x - 35, d.pos(b)[1]), (x - 35, y), (x - p, y))
            outputs.append(self.pin(q, "E"))
        self.pull(group, d.net(outputs[0]), d.net(outputs[1]), x, tick((top + lo) / 2))
        return outputs

    def termination(self, stage, out, x, y):
        d = self.d
        p = self.pitch
        members = set(stage["members"])
        net = one(set(d.spec["intent"]["signals"]) & set.union(*(d.networks(r) for r in members)), "output")
        bank = self.at(members, net)
        shunt = self.chain(members - set(bank), out, self.g)
        for i, (r, n) in enumerate(shunt):
            d.bias(r, n, x, y - p * (i + 1))
        d.flag(self.g, d.terminal(shunt[-1][0], self.g), length=10)
        for i, r in enumerate(bank):
            d.bias(r, out, x + p + 10, y + i * p, 180)
        d.shared_rail([d.terminal(r, net) for r in bank], "y", x + 2 * p)
        d.port((x + 2 * p, y), 0, net)
        d.shared_rail([d.terminal(r, out) for r in bank], "y", x + 25)
        return x + 25

    def feedback(self, stage, loop, x, y, top, branch):
        d = self.d
        out = d.net(loop["output"])
        sense = d.net(loop["sense"])
        p = self.pitch
        # Bring back the high impedance branch outside the through path.
        x0 = d.pos(loop["sense"])[0] + 15
        level = d.pos(loop["sense"])[1]
        for i, r in enumerate(loop["parallel"]):
            d.bias(r, sense, x0 + 35, level - i * p, 180)
        trunk = x0 + 70
        edge = top + 35
        d.path((x, y), (x, edge), (trunk, edge), (trunk, level), net=out)
        for n, xx in [(out, trunk), (sense, x0)]:
            d.shared_rail([d.terminal(r, n) for r in loop["parallel"]], "y", xx)
        low = self.chain(set(stage["members"]) - set(loop["parallel"]), sense, self.g)
        for i, (r, n) in enumerate(low):
            d.bias(r, n, x0, level - (len(loop["parallel"]) + i) * p)
        d.flag(self.g, d.terminal(low[-1][0], self.g), length=10)


def compose(d, stages):
    c = Circuit(d)
    p = c.pitch
    stage = lambda kind: one((t for t in stages if t["kind"] == kind), kind)
    loop = one(d.policy["loops"], "outer loop")
    out = d.net(loop["output"])
    rail = 4 * p + 25
    bottom = -rail
    upper = 2 * p
    lower = -2 * p + 20
    mid = tick((upper + lower) / 2)
    port, bus = c.differential(stage("differential"), loop["sense"], upper, rail, bottom)
    c.series(stage("series"), port, upper)
    gx = 5 * p + 5 * (d.variation // 2)
    top, base = c.bias(stage("bias"), bus, gx, upper, lower, rail, bottom)
    dx = gx + 3 * p
    src = c.driver(stage("driver"), top, base, dx, upper, lower)
    ends = []
    for sign, n, s in [(1, c.high, src[0]), (-1, c.low, src[1])]:
        array = one((t for t in stages if t["kind"] == "followers" and t["supply"] == n), "bank")
        ends.append(c.followers(array, s, dx + 2 * p + 5, rail, mid, sign, out))
    end = max(ends)
    tap = c.termination(stage("termination"), out, end + p + 15, mid)
    d.path((dx + 2 * p + 5, mid), (tap, mid), net=out)
    c.feedback(stage("return"), loop, end + 25, mid, rail, tap)
    for n, level in [(c.high, rail), (c.low, bottom)]:
        pins = [t for r in d.roles for t in d.terminals(r, n)]
        d.shared_rail(pins, "x", level)
        d.flag(n, (dx, level), 90 if n == c.high else 270, 5)
    d.island(c.g, "Local shunt and bias references across the closed signal loop")
    complete(d)
