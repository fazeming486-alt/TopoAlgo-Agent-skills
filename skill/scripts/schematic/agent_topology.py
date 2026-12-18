"""Pin evidence for reading a schematic before placement. No routing or coordinates."""

from collections import defaultdict
from itertools import combinations

from series_parallel import find_parallel_groups, find_series_chains


def describe(graph, zones, choices=()):
    # A connected subset of an IC with just two used pins is not a two-terminal part.
    nets = graph.nets
    rail = set(graph.rails)
    returns = set(graph.gnd)
    members = {r: name for name, z in zones.items() for r in z["parts"]}
    endpoints = defaultdict(list)
    for pin, net in sorted(nets.items()):
        endpoints[net].append(pin)
    pairs = {}
    for ref, card in graph.cards.items():
        if graph.kind[ref] not in {"capacitor", "resistor", "diode", "inductor"}:
            continue
        if len(card["units"]) != 1 or len(card["units"][0]["pins"]) != 2:
            continue
        pins = sorted(graph.ports[ref])
        if len(pins) == 2 and nets[pins[0]] != nets[pins[1]]:
            pairs[ref] = pins

    parallel = find_parallel_groups(nets, pairs)
    for row in parallel:
        by_zone = defaultdict(list)
        for r in row["members"]:
            by_zone[members[r]].append(r)
        row["drawingGroups"] = dict(by_zone)
        row["fitOneOf"] = [list(g) for g in choices if set(g) <= set(row["members"])]
    branches, inline, return_links = [], [], []
    for ref, pins in sorted(pairs.items()):
        a, b = (nets[p] for p in pins)
        if {a, b} & returns:
            branches.append({"part": ref, "kind": "return", "pins": pins, "nets": [a, b]})
            if graph.kind[ref] == "resistor" and not {a, b} <= rail:
                return_links.append({"part": ref, "sides": [a, b], "role": "candidate"})
        elif {a, b} & rail:
            branches.append({"part": ref, "kind": "rail", "pins": pins, "nets": [a, b]})
        # A candidate inserted element is not evidence of electrical direction.
        if graph.kind[ref] in {"resistor", "inductor", "diode"} and not {a, b} & returns:
            peers = [[p for p in endpoints[n] if p not in pins] for n in (a, b)]
            if all(peers) and (
                not {a, b} & rail or any(graph.roles[p] == "switch-node" for side in peers for p in side)
            ):
                roles = [{graph.roles[p] for p in side} for side in peers]
                direction = "unknown"
                if "bidirectional" in roles[0] and "bidirectional" in roles[1]:
                    direction = "bidirectional"
                for i in (0, 1):
                    if "output" in roles[i] and "input" in roles[1 - i] and "output" not in roles[1 - i]:
                        direction = "forward" if i == 0 else "reverse"
                inline.append(
                    {
                        "part": ref,
                        "pins": pins,
                        "nets": [a, b],
                        "peers": peers,
                        "direction": direction,
                        "tapped": any(len(side) > 1 for side in peers),
                    }
                )

    stages, switches = [], []
    for r, table in sorted(graph.ports.items()):
        by_role = defaultdict(list)
        for pin in sorted(table):
            by_role[graph.roles[pin]].append(pin)
        if by_role["switch-node"]:
            for pin in by_role["switch-node"]:
                for peer in endpoints[nets[pin]]:
                    ref = graph.physical[peer]
                    if ref in pairs and graph.kind[ref] == "inductor":
                        other = next(k for k in pairs[ref] if k != peer)
                        output = nets[other]
                        feedback = []
                        for fb in by_role["feedback"]:
                            if nets[fb] in returns:
                                feedback.append({"pin": fb, "node": nets[fb], "kind": "tied-return"})
                                continue
                            feedback.append(
                                {
                                    "pin": fb,
                                    "node": nets[fb],
                                    "upper": sorted(graph.between(output, nets[fb])),
                                    "lower": sorted({k for g in returns for k in graph.between(nets[fb], g)}),
                                }
                            )
                        supply = sorted(set(table.values()) & rail - returns - {output})
                        stages.append(
                            {
                                "core": r,
                                "inputs": supply,
                                "switch": pin,
                                "via": [peer, other],
                                "output": output,
                                "directTaps": sorted(p for p in table if nets[p] == output),
                                "taps": endpoints[output],
                                "feedback": feedback,
                            }
                        )
        if all(by_role[k] for k in ("gate", "source", "drain")):
            # Multiple physical D/S pads are kept in the pin inventory.
            terminals = {k: {nets[p] for p in by_role[k]} for k in ("gate", "source", "drain")}
            if all(len(ns) == 1 for ns in terminals.values()):
                device = {k: next(iter(ns)) for k, ns in terminals.items()}
                device.update(part=r, gateBranches=sorted(graph.between(device["gate"], device["source"])))
                switches.append(device)
    legs = []
    for high in switches:
        for low in switches:
            if (
                high["source"] == low["drain"]
                and high["source"] not in rail
                and low["source"] in returns
                and len({high["drain"], high["source"], low["source"]}) == 3
            ):
                legs.append({"upper": high, "lower": low, "midpoint": high["source"]})
    bridges = []
    for left, right in combinations(legs, 2):
        mids = [left["midpoint"], right["midpoint"]]
        links = sorted(graph.between(*mids))
        if links and mids[0] != mids[1]:
            bridges.append({"midpoints": mids, "links": links})
    links = [
        {"upstream": a["core"], "downstream": b["core"], "net": a["output"]}
        for a in stages
        for b in stages
        if a["core"] != b["core"] and a["output"] in b["inputs"]
    ]
    return {
        "series": find_series_chains(nets, rail, pairs),
        "parallel": parallel,
        "stageLinks": links,
        "inlineCandidates": inline,
        "branches": branches,
        "returnCandidates": return_links,
        "junctions": {n: ps for n, ps in endpoints.items() if len(ps) > 2},
        "stages": stages,
        "halfBridges": legs,
        "midpointLinks": bridges,
        "boundaries": sorted(graph.cuts),
        "returns": sorted(returns),
    }
