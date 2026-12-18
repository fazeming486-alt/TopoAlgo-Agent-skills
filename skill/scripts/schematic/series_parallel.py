"""General series, parallel and series-parallel two-terminal analysis, layout and audit."""

from collections import Counter, defaultdict
from itertools import combinations
from math import ceil

from orthogonal import GRID, tick, up


def two_terminal_graph(nets_by_pin, component_ids=None):
    """Build {part_id: {pin_num: net}} for two-terminal parts with two distinct nets."""
    pins_of = defaultdict(dict)
    for pin, net in nets_by_pin.items():
        part_id, num = pin.rsplit(".", 1)
        if component_ids is not None and part_id not in component_ids:
            continue
        pins_of[part_id][num] = net
    two_pin = {}
    for part_id, table in pins_of.items():
        if len(table) == 2 and len(set(table.values())) == 2:
            two_pin[part_id] = table
    return two_pin


def find_parallel_groups(nets_by_pin, component_ids=None):
    """Detect all parallel groups (2+ two-terminal parts sharing exact endpoint nets)."""
    two_pin = two_terminal_graph(nets_by_pin, component_ids)
    buckets = defaultdict(list)
    for part_id, table in sorted(two_pin.items()):
        buckets[tuple(sorted(table.values()))].append(part_id)
    return [
        dict(endpoints=list(endpoints), members=members)
        for endpoints, members in sorted(buckets.items())
        if len(members) >= 2
    ]


def find_series_chains(nets_by_pin, rails=(), component_ids=None):
    """Detect maximal series chains (2+ two-terminal parts joined at degree-2 nodes)."""
    two_pin = two_terminal_graph(nets_by_pin, component_ids)
    total_degree = Counter(nets_by_pin.values())
    node_parts = defaultdict(list)
    for part_id, table in two_pin.items():
        for net in table.values():
            node_parts[net].append(part_id)

    rails_set = set(rails)
    # A valid interior series junction has exactly 2 connected pins total (both from two_pin parts)
    # and is not a global supply/return rail.
    junctions = {
        net
        for net, deg in total_degree.items()
        if deg == 2 and net not in rails_set and len(node_parts[net]) == 2 and node_parts[net][0] != node_parts[net][1]
    }
    adj = defaultdict(set)
    for net in junctions:
        a, b = node_parts[net]
        adj[a].add((b, net))
        adj[b].add((a, net))

    visited = set()
    chains = []
    # Walk open chains starting from chain endpoints (degree 1 in adj), then any simple cycles.
    for start in sorted(adj):
        if start in visited or len(adj[start]) != 1:
            continue
        chain = [start]
        nodes = []
        visited.add(start)
        cur = start
        while True:
            nxt = [(nb, jn) for nb, jn in sorted(adj[cur]) if nb not in visited]
            if not nxt:
                break
            nb, jn = nxt[0]
            visited.add(nb)
            chain.append(nb)
            nodes.append(jn)
            cur = nb
        if len(chain) >= 2:
            end_a = next(n for n in two_pin[chain[0]].values() if n != nodes[0])
            end_b = next(n for n in two_pin[chain[-1]].values() if n != nodes[-1])
            chains.append(dict(members=chain, junctions=nodes, endpoints=[end_a, end_b]))
    return chains


def _sp_macro_cascade(two_pin, nets_by_pin, rails_set):
    """Reduce a two-terminal network via alternating parallel & series contractions into a clean cascade."""
    sub_deg = Counter(n for table in two_pin.values() for n in table.values())
    total_deg = Counter(nets_by_pin.values())
    # Nodes that only appear inside this subnetwork and aren't rails can collapse cleanly;
    # tap nodes with external fanout (degree > sub_deg) split stages along the main path.
    edges = []
    for r in sorted(two_pin):
        u, v = sorted(two_pin[r].values())
        edges.append(dict(op="single", role=r, ends=[u, v]))

    changed = True
    while changed and len(edges) > 1:
        changed = False
        # Collapse parallel multi-edges sharing exact unordered endpoints.
        buckets = defaultdict(list)
        for e in edges:
            buckets[tuple(sorted(e["ends"]))].append(e)
        if any(len(g) > 1 for g in buckets.values()):
            new_edges = []
            for ends, g in sorted(buckets.items()):
                if len(g) == 1:
                    new_edges.append(g[0])
                else:
                    new_edges.append(dict(op="parallel", ends=list(ends), items=g))
                    changed = True
            edges = new_edges
            continue

        # Collapse pure internal degree-2 junctions (not rails, not external ports).
        by_node = defaultdict(list)
        for i, e in enumerate(edges):
            by_node[e["ends"][0]].append(i)
            by_node[e["ends"][1]].append(i)
        for node in sorted(by_node):
            idxs = by_node[node]
            if (
                len(idxs) == 2
                and node not in rails_set
                and sub_deg[node] == total_deg[node] == 2
            ):
                i, j = idxs
                if i == j:
                    continue
                ea, eb = edges[i], edges[j]
                other_a = ea["ends"][1] if ea["ends"][0] == node else ea["ends"][0]
                other_b = eb["ends"][1] if eb["ends"][0] == node else eb["ends"][0]
                if other_a == other_b:
                    continue
                seq = []
                seq.extend(ea["items"] if ea["op"] == "series" else [ea])
                seq.extend(eb["items"] if eb["op"] == "series" else [eb])
                merged = dict(op="series", ends=[other_a, other_b], items=seq, via=node)
                edges = [e for k, e in enumerate(edges) if k not in (i, j)] + [merged]
                changed = True
                break

    if len(edges) == 1:
        root = edges[0]
        if root["op"] in ("series", "parallel"):
            return dict(kind="sp_cascade", stages=[root], high=root["ends"][0], low=root["ends"][1])
        return None

    # Order remaining open chain of macro blocks along external tap nodes (e.g. VOUT -> V_SENSE -> GND).
    by_node = defaultdict(list)
    for i, e in enumerate(edges):
        by_node[e["ends"][0]].append(i)
        by_node[e["ends"][1]].append(i)
    deg1 = [n for n, idxs in by_node.items() if len(idxs) == 1]
    if len(deg1) != 2 or any(len(idxs) > 2 for idxs in by_node.values()):
        return None
    returns_names = {"GND", "VSS", "PGND", "AGND", "VEE", "COM"}
    non_ret_rails = [n for n in sorted(deg1) if n in rails_set and n.upper() not in returns_names]
    non_ret = [n for n in sorted(deg1) if n.upper() not in returns_names]
    start = non_ret_rails[0] if non_ret_rails else (non_ret[0] if non_ret else sorted(deg1)[0])

    ordered = []
    cur = start
    used_idx = set()
    while len(ordered) < len(edges):
        nxt_list = [i for i in by_node[cur] if i not in used_idx]
        if len(nxt_list) != 1:
            return None
        ei = nxt_list[0]
        used_idx.add(ei)
        e = dict(edges[ei])
        other = e["ends"][1] if e["ends"][0] == cur else e["ends"][0]
        e["ends"] = [cur, other]
        ordered.append(e)
        cur = other
    return dict(kind="sp_cascade", stages=ordered, high=start, low=cur)


def decompose_branch_network(nets_by_pin, members, rails=()):
    """Decompose a two-terminal-only group into pure series, parallel branches, or SP cascade."""
    two_pin = two_terminal_graph(nets_by_pin, set(members))
    if set(two_pin) != set(members) or not members:
        return None

    # Case 1: Pure single series chain across all members.
    chains = find_series_chains(nets_by_pin, rails=rails, component_ids=set(members))
    if len(chains) == 1 and set(chains[0]["members"]) == set(members):
        return dict(kind="series", **chains[0])

    # Case 2: Multiple parallel branches between a common pair (high, low), where each branch
    # is either 1 device or a linear chain of 2+ devices linked by exclusive degree-2 interior nodes.
    total_degree = Counter(nets_by_pin.values())
    by_net = defaultdict(set)
    for r, table in two_pin.items():
        for n in table.values():
            by_net[n].add(r)
    rails_set = set(rails)
    # Candidate anchor pairs are pairs of nets with >=2 total touching parts (prefer rails first).
    anchors = sorted(
        by_net,
        key=lambda n: (n not in rails_set, n in rails_set and n == rails[-1] if rails else False, -len(by_net[n]), n),
    )
    for high, low in combinations(anchors, 2):
        if high in rails_set and low in rails_set:
            if rails and rails.index(high) > rails.index(low):
                high, low = low, high
        elif low in rails_set and high not in rails_set:
            high, low = low, high
        remaining = set(members)
        branches = []
        ok = True
        for seed in sorted(by_net[high] & remaining):
            if seed not in remaining:
                continue
            branch = [seed]
            remaining.remove(seed)
            cur_net = next(n for n in two_pin[seed].values() if n != high)
            while cur_net != low:
                if cur_net in rails_set or cur_net == high or total_degree[cur_net] != 2:
                    ok = False
                    break
                nxt = [r for r in by_net[cur_net] if r in remaining]
                if len(nxt) != 1:
                    ok = False
                    break
                r = nxt[0]
                branch.append(r)
                remaining.remove(r)
                cur_net = next(n for n in two_pin[r].values() if n != cur_net)
            if not ok:
                break
            branches.append(branch)
        if ok and not remaining and len(branches) >= 2:
            return dict(kind="parallel_branches", high=high, low=low, branches=branches)

    # Case 3: Mixed series-parallel divider / filter / ladder via SP contraction.
    return _sp_macro_cascade(two_pin, nets_by_pin, rails_set)


def _place_anchor_mark(d, net, pt, angle, length=25):
    rails = set(d.spec["intent"]["rails"])
    if net in rails:
        d.flag(net, pt, angle, min(length, 15))
    else:
        d.port(pt, angle, net, length=max(length, up(len(net) * 6 + 15)))


def draw_series_chain(d, info):
    """Place an N-element series chain horizontally left-to-right with clean orthogonal links."""
    members = list(info["members"])
    if d.variation % 2:
        members.reverse()
        start_net, end_net = info["endpoints"][1], info["endpoints"][0]
    else:
        start_net, end_net = info["endpoints"][0], info["endpoints"][1]
    step = max(d.pitch + 15, up(max(d.span(r) for r in members) + 30))
    cur_net = start_net
    x = 0
    for i, r in enumerate(members):
        d.put(r, x + i * step, 0, d.orient(r, cur_net, 180))
        left_pin = d.terminal(r, cur_net)
        if i == 0:
            _place_anchor_mark(d, start_net, left_pin, 180)
        else:
            d.path(prev_pin, left_pin, net=cur_net)
            d.require(prev_pin, left_pin)
        cur_net = d.other(r, cur_net)
        prev_pin = d.terminal(r, cur_net)
    _place_anchor_mark(d, end_net, prev_pin, 0)


def draw_parallel_branches(d, info):
    """Place N parallel branches (each 1..K parts in series) between top/bottom bus rails."""
    high, low = info["high"], info["low"]
    branches = [list(b) for b in info["branches"]]
    if d.variation >= 2:
        branches.reverse()
    mids = [
        d.other(r, n)
        for b in branches
        if len(b) > 1
        for r, n in zip(b[:-1], [high])
    ]
    pitch = max(d.pitch + 10, *[up(len(n) * 6 + 24) for n in mids])
    max_len = max(len(b) for b in branches)
    cell_h = max(55, up(max(d.span(r) for b in branches for r in b) + d.pad * 2 + 10))
    bottom = 0
    top = max_len * cell_h + 20

    top_taps = []
    bot_taps = []
    for col, branch in enumerate(branches):
        cx = col * pitch
        cur_net = high
        prev_pin = None
        for idx, r in enumerate(branch):
            cy = tick(top - 10 - (idx + 0.5) * ((top - bottom - 20) / len(branch)))
            d.put(r, cx, cy, d.orient(r, cur_net, 90))
            in_pin = d.terminal(r, cur_net)
            if idx == 0:
                top_taps.append(in_pin)
            else:
                d.path(prev_pin, in_pin, net=cur_net)
                d.require(prev_pin, in_pin)
            cur_net = d.other(r, cur_net)
            prev_pin = d.terminal(r, cur_net)
        bot_taps.append(prev_pin)

    d.shared_rail(top_taps, "x", top, net=high)
    d.shared_rail(bot_taps, "x", bottom, net=low)
    _place_anchor_mark(d, high, (0, top), 90, 10)
    _place_anchor_mark(d, low, (0, bottom), 270, 10)


def _flatten_series_nodes(node, enter_net):
    """Return ordered list of two-terminal leaf roles inside a series macro."""
    if node["op"] == "single":
        return [(node["role"], enter_net, node["ends"][1] if node["ends"][0] == enter_net else node["ends"][0])]
    if node["op"] == "series":
        items = list(node["items"])
        # Order items by adjacency starting from enter_net.
        ordered = []
        cur = enter_net
        pool = list(items)
        while pool:
            idx = next(i for i, e in enumerate(pool) if cur in e["ends"])
            item = pool.pop(idx)
            nxt = item["ends"][1] if item["ends"][0] == cur else item["ends"][0]
            ordered.extend(_flatten_series_nodes(item, cur))
            cur = nxt
        return ordered
    raise ValueError(f"nested parallel inside series cascade: {node}")


def draw_sp_cascade(d, info):
    """Draw a series-parallel cascade cleanly; shunt-to-return tail renders vertically like a divider."""
    stages = list(info["stages"])
    returns = set(d.spec["intent"].get("returns", [d.common]))
    rails = set(d.spec["intent"]["rails"])
    step_x = max(d.pitch + 15, up(max(d.span(r) for r in d.roles) + 30))

    # Check whether final stage is a shunt leg down to return rail (classic divider / RC filter).
    shunt_tail = (
        len(stages) >= 2
        and stages[-1]["ends"][1] in returns
        and stages[-1]["op"] in ("parallel", "single")
    )
    horz_stages = stages[:-1] if shunt_tail else stages
    x = 0
    prev_pin = None
    for s_idx, st in enumerate(horz_stages):
        in_net, out_net = st["ends"]
        if st["op"] == "parallel":
            # Parallel block inline horizontally (stacked vertically).
            leaves = [e["role"] for e in st["items"]]
            n_items = len(leaves)
            ys = [tick(((n_items - 1) / 2 - k) * 45) for k in range(n_items)]
            half_w = up(max(d.span(r) for r in leaves) / 2)
            left_x = x - half_w - 15
            right_x = x + half_w + 15
            taps_l, taps_r = [], []
            for r, cy in zip(leaves, ys):
                d.put(r, x, cy, d.orient(r, in_net, 180))
                tl = d.terminal(r, in_net)
                tr = d.terminal(r, out_net)
                taps_l.append(tl)
                taps_r.append(tr)
            d.shared_rail(taps_l, "y", left_x, net=in_net)
            d.shared_rail(taps_r, "y", right_x, net=out_net)
            if s_idx == 0:
                _place_anchor_mark(d, in_net, (left_x, 0), 180)
            else:
                d.path(prev_pin, (left_x, 0), net=in_net)
                d.require(prev_pin, *taps_l)
            prev_pin = (right_x, 0)
            prev_req = taps_r
            x += step_x
        else:
            seq = _flatten_series_nodes(st, in_net)
            for l_idx, (r, n_in, n_out) in enumerate(seq):
                d.put(r, x, 0, d.orient(r, n_in, 180))
                tl = d.terminal(r, n_in)
                tr = d.terminal(r, n_out)
                if s_idx == 0 and l_idx == 0:
                    _place_anchor_mark(d, n_in, tl, 180)
                else:
                    d.path(prev_pin, tl, net=n_in)
                    if isinstance(prev_pin, str):
                        d.require(prev_pin, tl)
                    else:
                        d.require(*prev_req, tl)
                prev_pin = tr
                prev_req = [tr]
                x += step_x

    if shunt_tail:
        tail = stages[-1]
        tap_net, gnd_net = tail["ends"]
        bx = tick(x - step_x / 2 + 25)
        if tail["op"] == "single":
            r = tail["role"]
            cy = -40
            d.put(r, bx, cy, d.orient(r, tap_net, 90))
            top_p = d.terminal(r, tap_net)
            bot_p = d.terminal(r, gnd_net)
            d.path(prev_pin, (bx, 0), top_p, net=tap_net)
            d.require(*(prev_req if isinstance(prev_pin, tuple) else [prev_pin]), top_p)
            _place_anchor_mark(d, gnd_net, bot_p, 270, 10)
            if tap_net not in rails:
                _place_anchor_mark(d, tap_net, (bx, 0), 0, 35)
        else:
            leaves = [e["role"] for e in tail["items"]]
            pitch = max(d.pitch, 55)
            end_x = d.parallel_bank(leaves, tap_net, gnd_net, bx, -35, pitch, 0, -70)
            d.path(prev_pin, (bx, 0), net=tap_net)
            d.require(*(prev_req if isinstance(prev_pin, tuple) else [prev_pin]), *[d.terminal(r, tap_net) for r in leaves])
            _place_anchor_mark(d, gnd_net, (bx, -70), 270, 10)
            if tap_net not in rails:
                _place_anchor_mark(d, tap_net, (end_x, 0), 0, 35)
    else:
        out_net = horz_stages[-1]["ends"][1]
        if isinstance(prev_pin, str):
            _place_anchor_mark(d, out_net, prev_pin, 0)
        else:
            _place_anchor_mark(d, out_net, prev_pin, 0)


def audit_series_parallel(expected_pins, pin_comparison, rails=()):
    """Audit every detected series chain and parallel group against reconstructed physical islands."""
    nets_by_pin = {pin: net for pin, net in expected_pins.items() if not net.startswith("!")}
    chains = find_series_chains(nets_by_pin, rails=rails)
    parallels = find_parallel_groups(nets_by_pin)

    pins_of = defaultdict(dict)
    for pin, net in nets_by_pin.items():
        part_id, num = pin.rsplit(".", 1)
        pins_of[part_id][num] = pin

    series_report = []
    for c in chains:
        junctions_ok = True
        junction_details = []
        for a, b, jnet in zip(c["members"], c["members"][1:], c["junctions"]):
            pa = next(p for p in pins_of[a].values() if expected_pins[p] == jnet)
            pb = next(p for p in pins_of[b].values() if expected_pins[p] == jnet)
            ia = pin_comparison.get(pa, {}).get("island")
            ib = pin_comparison.get(pb, {}).get("island")
            ok = bool(ia and ia == ib)
            junctions_ok = junctions_ok and ok
            junction_details.append(dict(net=jnet, pins=[pa, pb], island=ia if ok else None, intact=ok))
        series_report.append(
            dict(
                members=c["members"],
                endpoints=c["endpoints"],
                intact=junctions_ok,
                junctions=junction_details,
            )
        )

    parallel_report = []
    for g in parallels:
        end_ok = True
        terminal_sets = {}
        for end_net in g["endpoints"]:
            group_pins = [
                p
                for r in g["members"]
                for p in pins_of[r].values()
                if expected_pins[p] == end_net
            ]
            islands = {pin_comparison.get(p, {}).get("island") for p in group_pins}
            observed = {pin_comparison.get(p, {}).get("observed") for p in group_pins}
            ok = all(pin_comparison.get(p, {}).get("island") for p in group_pins) and observed == {end_net}
            if end_net.startswith("$") and len(islands) != 1:
                ok = False
            end_ok = end_ok and ok
            terminal_sets[end_net] = group_pins
        parallel_report.append(
            dict(
                endpoints=g["endpoints"],
                members=g["members"],
                terminals=terminal_sets,
                intact=end_ok,
            )
        )
    return dict(seriesChains=series_report, parallelGroups=parallel_report)
