"""Generate cold-start local intents from terminal incidence only.

Input has no original positions, drawing, hierarchy guesses or ordering. Keep
named interfaces between groups, while anonymous connections stay mandatory.
Results are local candidates, never a placement authorization.
"""

import sys
from collections import defaultdict
from pathlib import Path

from anatomy import decompose
from automatic import local_candidates, signature
from geometry import box, normalize
from layout import branch_families, topology
from live import dump, read


def group(spec):
    """Partition at named interfaces. Group rail-only parallels instead of singleton symbols."""
    nets = topology(spec)
    keys = [c["id"] for c in spec["connectivity"]["components"]]
    root = {k: k for k in keys}
    rails = set(spec["intent"]["rails"])

    def find(k):
        while k != root[k]:
            root[k] = root[root[k]]
            k = root[k]
        return k

    def union(a, b):
        a, b = find(a), find(b)
        if a != b:
            root[max(a, b)] = min(a, b)

    nodes = defaultdict(list)
    by = defaultdict(set)
    for t, n in nets.items():
        k = t.rsplit(".", 1)[0]
        by[k].add(n)
        nodes[n].append(k)
    boundaries = set(spec["intent"].get("interfaces", []))
    if not boundaries <= set(spec["intent"]["signals"]) or any(k.startswith("$") for k in boundaries):
        raise ValueError("only explicit named signals can cross a block")
    for n, ids in nodes.items():
        if n.startswith("$") or (n not in rails | boundaries and len(set(ids)) == 2):
            for k in ids[1:]:
                union(k, ids[0])
    known = set()
    for bundle in spec["intent"].get("associations", []):
        if (
            len(bundle) < 2
            or len(bundle) != len(set(bundle))
            or set(bundle) - root.keys()
            or known.intersection(bundle)
        ):
            raise ValueError(("ambiguous functional ownership", bundle))
        known.update(bundle)
        for k in bundle[1:]:
            union(k, bundle[0])
    protected = spec["intent"].get("pinOwners", {})
    for part, pin in protected.items():
        if pin not in nets or nets[pin] not in by[part]:
            raise ValueError(("unknown owner pin", part, pin))
        union(part, pin.rsplit(".", 1)[0])
    for b in decompose(spec)["parallel"]:
        if set(b["endpoints"]) <= rails and not any(k in known or k in protected for k in b["members"]):
            for k in b["members"][1:]:
                union(k, b["members"][0])
    groups = defaultdict(list)
    for k in sorted(keys):
        groups[find(k)].append(k)
    return list(groups.values())


def order(members, nets, sizes):
    """Root each signal cascade at a high degree unit. Put sorted loads on subsequent levels."""
    adj = defaultdict(set)
    for node in nets.values():
        hit = set(members) & node
        for k in hit:
            adj[k] |= hit - {k}
    seed = min(members, key=lambda k: (-sizes[k], -len(adj[k]), k))
    remain = set(members)
    layer = {seed}
    rows = []
    while remain:
        current = sorted(layer or remain)
        for i in range(0, len(current), 5):
            rows.append(current[i : i + 5])
        remain -= set(current)
        layer = set.union(*(adj[k] for k in current)) & remain
    return rows


def study(folder):
    neutral = read(folder / "terminal-model.json")
    spec = neutral["model"]
    measured = neutral["symbols"]
    if set(neutral) != {"symbols", "model", "sizes", "instances"} or set(measured) != {"components"}:
        raise ValueError("unexpected evidence field")
    if any(
        t["x"]
        or t["y"]
        or t.get("rotation")
        or t.get("mirror")
        or set(t) - {"componentType", "designator", "x", "y", "rotation", "pins", "bbox"}
        for t in measured["components"]
    ):
        raise ValueError("not a normalized symbol")
    if set(spec) != {"intent", "connectivity"} or set(spec["connectivity"]) != {
        "components",
        "connections",
        "nets",
    }:
        raise ValueError("unexpected circuit evidence field")
    intent = spec["intent"]
    allowed = {
        "roles",
        "pinOwners",
        "lcsc",
        "sheet",
        "keepouts",
        "rails",
        "signals",
        "returns",
        "interfaces",
        "associations",
    }
    if set(intent) - allowed or set(intent["rails"]) & set(intent["signals"]):
        raise ValueError("unexpected layout field or overlapping signal domain")
    connected = topology(spec)
    ids = set()
    pins = set()
    for c in spec["connectivity"]["components"]:
        if set(c) != {"id", "ref", "pins"} or c["id"] in ids or c["ref"] != c["id"]:
            raise ValueError("ambiguous symbol identity")
        ids.add(c["id"])
        for pin in c["pins"]:
            k = c["id"] + "." + pin["number"]
            if (
                k in pins
                or sum(
                    [
                        k in connected,
                        bool(pin.get("noConnected")),
                        pin.get("connectionState") == "unconnected",
                    ]
                )
                != 1
            ):
                raise ValueError(("ambiguous terminal", k))
            pins.add(k)
    if set(neutral["instances"]) != ids or {t["designator"] for t in measured["components"]} != ids:
        raise ValueError("instance inventory")
    physical = set()
    for component in measured["components"]:
        k = component["designator"]
        inst = neutral["instances"][k]
        if not inst.get("physical") or not inst.get("unit") or not inst.get("device"):
            raise ValueError(("unresolved unit", k))
        for pin in component["pins"]:
            t = (inst["physical"], pin["pinNumber"])
            if t in physical or k + "." + pin["pinNumber"] not in pins:
                raise ValueError(("duplicate or unknown physical pin", t))
            physical.add(t)
    if len(physical) != len(pins):
        raise ValueError("missing physical pins")
    for component in measured["components"]:
        if any(set(pin) != {"pinNumber", "pinName", "x", "y", "rotation"} for pin in component["pins"]):
            raise ValueError("unknown pin data in normalized symbol")
    if any(box(t["bbox"])[:2] != (0, 0) for t in neutral["sizes"]["items"]):
        raise ValueError("unexpected absolute text position")
    roles = spec["intent"]["roles"]
    if roles:
        raise ValueError("unexpected group assignment")
    sizes, shapes = normalize(measured, neutral["sizes"])
    nodes = defaultdict(set)
    for k, n in topology(spec).items():
        if n not in spec["intent"]["rails"]:
            nodes[n].add(k.rsplit(".", 1)[0])
    degrees = {c["id"]: len(c["pins"]) for c in spec["connectivity"]["components"]}
    groups = group(spec)
    if not spec["intent"].get("returns") and not any(
        k.upper() in {"GND", "AGND", "DGND", "PGND", "VSS"} for k in spec["intent"]["rails"][-1:]
    ):
        raise ValueError("Explicit return domain required for layout")
    if intent.get("returns") and intent["rails"][-1] not in intent["returns"]:
        raise ValueError("common return must belong to returns")
    if not set(spec["intent"].get("returns", [])) <= set(spec["intent"]["rails"]):
        raise ValueError("Unknown return domain")
    # Produce explicit role membership and one local solution per connected component.
    report = dict(
        digest=signature(neutral),
        parts=len(degrees),
        modules=[],
        solved=0,
        covered=0,
        limitations=["offline only", "native text dimensions estimated", "no global page pass"],
    )
    for i, rs in enumerate(groups):
        z = "block" + str(i + 1)
        roles[z] = {r: r for r in rs}
        rows = order(rs, nodes, degrees)
        policy = dict(
            title=z,
            core=[rows[0][0]],
            direction="forward",
            stages=[dict(kind="signal", members=row) for row in rows],
        )
        record = dict(zone=z, members=rs, intent=policy, attempts=[])
        if len(rs) > 1 and all(degrees[r] == 2 for r in rs):
            if any({r for leg in b["branches"] for r in leg} == set(rs) for b in branch_families(spec, z)):
                record["bank"] = dict(core=[], title=z)
            else:
                local = [{n for p, n in topology(spec).items() if p.rsplit(".", 1)[0] == r} for r in rs]
                common = set.intersection(*local)
                if (
                    len(common) == 1
                    and common <= set(spec["intent"]["rails"])
                    and all(len(ns) == 2 for ns in local)
                    and len(set.union(*local)) == len(rs) + 1
                ):
                    record["bank"] = dict(core=[], title=z, stages=[dict(kind="pulls", members=rs)])
        choices = []
        if "bank" in record:
            record["bankAttempts"] = []
            choices = local_candidates(
                spec, measured, sizes, shapes, z, record["bank"], record["bankAttempts"]
            )
            if choices:
                record["selectedPolicy"] = "bank"
        report["modules"].append(record)
        try:
            choices = choices or local_candidates(
                spec, measured, sizes, shapes, z, policy, record["attempts"]
            )
        except (ValueError, KeyError, TypeError, AssertionError, IndexError, StopIteration) as e:
            record["error"] = repr(e)
            choices = []
        if not choices:
            alternate = dict(
                title=z, core=policy["core"], stages=[dict(kind="bundle", members=row) for row in rows]
            )
            record["alternate"] = alternate
            record["bundleAttempts"] = []
            choices = local_candidates(
                spec, measured, sizes, shapes, z, alternate, record["bundleAttempts"]
            )
            if choices:
                record["selectedPolicy"] = "alternate"
        # Don't wrap dense fanout into arbitrary five-item chunks. Compare a single
        # pitch-matched column in the core's pin order against the general solution.
        core = policy["core"][0]
        drive = {n for n, ids in nodes.items() if core in ids}
        branches = [r for r in rs if degrees[r] == 2 and any(r in nodes[n] for n in drive)]
        remainder = [r for r in rs if r not in branches and r != core]
        if degrees[core] > 2 and len(branches) > 5 and len(remainder) <= 5:
            fan = dict(
                title=z,
                core=[core],
                stages=[dict(kind="bundle", members=g) for g in ([core], branches, remainder) if g],
            )
            record.update(fan=fan, fanAttempts=[])
            candidates = local_candidates(spec, measured, sizes, shapes, z, fan, record["fanAttempts"])
            if candidates and (not choices or candidates[0]["score"] < choices[0]["score"]):
                choices = candidates
                record["selectedPolicy"] = "fan"
        if choices:
            record["score"] = choices[0]["score"]
            record["winner"] = choices[0]["variant"]
            record["rect"] = choices[0]["rect"]
            record["planDigest"] = signature(choices[0]["plan"])
            record["extent"] = [choices[0]["w"], choices[0]["h"]]
            report["covered"] += len(rs)
            report["solved"] += 1
            dump(folder / (z + ".json"), choices[0]["plan"])
        dump(folder / "partial.json", report)
    report["total"] = len(groups)
    report["failed"] = len(groups) - report["solved"]
    report["multiPartModules"] = sum(len(q["members"]) > 1 for q in report["modules"])
    report["multiPartSolved"] = sum(len(q["members"]) > 1 and "winner" in q for q in report["modules"])
    dump(folder / "local-study.json", report)
    print(
        "Feasible local modules",
        report["solved"],
        "/",
        report["total"],
        "covered symbols",
        report["covered"],
        "/",
        len(degrees),
    )


if __name__ == "__main__":
    study(Path(sys.argv[1]))
