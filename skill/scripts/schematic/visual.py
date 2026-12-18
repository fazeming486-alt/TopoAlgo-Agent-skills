"""Independent drawing tests. No solver-generated group is trusted as the definition of a loop."""

from itertools import pairwise

from audit import edges, islands, locate, native_lines
from geometry import MARK_TEXT_CLEARANCE, flag_caption, flag_glyph, label_area, rect_clearance
from layout import bounds, box, intersects, on, topology
from planner import channel_deviation


def matched_channel(plan, group, roles):
    """Compare explicit electrical counterparts, skipping intentionally asymmetric branches."""
    a, b = group["zones"]
    mirror = group["mode"] == "mirror"
    sign = -1 if mirror else 1
    pairs = [(roles[a][u], roles[b][v]) for u, v in group["pairs"]]
    parts = plan["parts"]
    first, second = (parts[k] for k in pairs[0])

    def xy(point, anchor, factor):
        return (factor * (point[0] - anchor["x"]), point[1] - anchor["y"])

    issues = []
    for i, (u, v) in enumerate(pairs):
        c, t = parts[u], parts[v]
        expected = (180 - c["rotation"]) % 360 if mirror else c["rotation"]
        left = (*xy((c["x"], c["y"]), first, sign), expected)
        right = (*xy((t["x"], t["y"]), second, 1), t["rotation"])
        if left != right:
            issues.append(["channel-drift", a, b, i, left, right])
    # Full routes are comparable only for complete mappings.
    if len(pairs) == len(roles[a]) == len(roles[b]):

        def segments(z, p, factor):
            return {
                tuple(sorted((xy(u, p, factor), xy(v, p, factor))))
                for u, v, n, zone in edges(plan)
                if zone == z
            }

        diff = segments(a, first, sign) ^ segments(b, second, 1)
        if diff:
            issues.append(["channel-wiring", a, b, len(diff), sorted(diff)[:4]])
    return issues


def symmetric_channel(plan, sets, roles=None):
    """Compare relative placements in the role order, allowing explicitly omitted branches."""
    issues = []
    for ids in sets:
        if isinstance(ids, dict):
            issues.extend(matched_channel(plan, ids, roles))
            continue
        if len(ids) < 2:
            continue

        def signature(z):
            members = [v for v in plan["parts"].values() if v["zone"] == z]
            if not members:
                return []
            core = members[0]
            return [(p["x"] - core["x"], p["y"] - core["y"], p["rotation"]) for p in members]

        for a, b in pairwise(ids):
            first = signature(a)
            other = signature(b)
            if not first or not other:
                continue
            for i, (u, v) in enumerate(zip(first, other)):
                if u != v:
                    issues.append(["channel-drift", a, b, i, u, v])
    return issues


def mark_readability(plan, strict_zones=(), glyph_zones=()):
    """Separate calibrated power/return visibility from electrical acceptance.

    Geometry comes from the flag strokes and caption envelopes, not wire
    connectivity, junction counts, or the preview's original tiny icon.
    Only matched/calibrated analog layouts use these observations as a gate.
    This does not constitute native glyph measurement for the current run.
    """
    line_boxes = [(bounds(a, b), net) for a, b, net, _ in edges(plan)]
    attributes = {}
    for item in plan.get("predicted", ()):
        owner = plan.get("parts", {}).get(item["id"].rsplit(".", 1)[0], {})
        attributes.setdefault(owner.get("zone"), []).append((item["id"], box(item["bbox"])))
    errors = []
    glyph_hits = []
    near_text = []
    min_gap = None
    for m in plan.get("marks", ()):
        strokes = flag_glyph(m)
        if not strokes:
            continue
        zone, net = m["zone"], m["net"]
        pt = (m["x"], m["y"])
        glyph = [bounds(a, b) for a, b in strokes]
        # Retain one diagnostic per marker/foreign net, even if several bars or
        # adjoining segments touch. The 1u tolerance includes both 0.5u strokes.
        for foreign in sorted({
            n for segment, n in line_boxes if n != net and any(intersects(s, segment, 1) for s in glyph)
        }):
            hit = ["flag-glyph-on-wire", zone, net, foreign, pt]
            glyph_hits.append(hit)
            if zone in strict_zones or zone in glyph_zones:
                errors.append(hit)
        caption = flag_caption(m)
        for key, area in attributes.get(zone, ()):
            gap = rect_clearance(caption, area)
            min_gap = gap if min_gap is None else min(min_gap, gap)
            if gap < MARK_TEXT_CLEARANCE:
                hit = ["flag-caption-clearance", zone, net, key, round(gap, 2), caption]
                near_text.append(hit)
                if zone in strict_zones:
                    errors.append(hit)
    envelope = {}
    if glyph_zones:
        from rail_glyph_reroute import envelope_contacts

        lines = [(a,b,n) for a,b,n,_ in edges(plan)]
        envelope["glyphEnvelopeOnWire"] = [
            ["flag-envelope-on-wire", m["zone"], m["net"], n, (m["x"],m["y"])]
            for m in plan.get("marks", ()) if m["zone"] in glyph_zones
            for n in sorted(envelope_contacts(m, lines))
        ]
    return {
        **envelope,
        "glyphOnWire": glyph_hits,
        "nearAttribute": near_text,
        "minCaptionAttributeGap": round(min_gap, 2) if min_gap is not None else None,
        "errors": errors,
        "nativeMeasured": False,
    }


def evaluate(spec, intent, plan, data=None):
    nets = topology(spec)
    lines = native_lines(data) if data else edges(plan)
    ids, xx = islands(lines)
    physical = {}
    for pin, xy in plan["pins"].items():
        physical[pin] = {root for root, (a, b, *_) in zip(ids, lines) if on(xy[:2], a, b)}
    errors = []
    issues = []
    if spec["intent"].get("frameStyle"):
        from readability import check_notes

        bad, notes = check_notes(plan, spec)
        errors += bad
        issues += notes
    loops = []
    paths = []
    blocked = []

    def require(pins, kind):
        if (
            not pins
            or len({nets.get(k) for k in pins}) != 1
            or not set.intersection(*(physical.get(k, set()) for k in pins))
        ):
            errors.append([kind, *pins])

    if spec["intent"].get("framing") == "content":
        for peripheral, owner in spec["intent"].get("pinOwners", {}).items():
            terminals = [
                k for k, n in nets.items() if k.rsplit(".", 1)[0] == peripheral and n == nets.get(owner)
            ]
            if not terminals:
                errors.append(["owner-mismatch", peripheral, owner])
            else:
                require([owner, *terminals], "owner-detached")

    def endpoints(role):
        return [k for k in nets if k.rsplit(".", 1)[0] == role]

    for z, policy in intent["zones"].items():
        roles = spec["intent"]["roles"][z]

        def expand(pin, roles=roles):
            r, q = pin.rsplit(".", 1)
            return roles[r] + "." + q

        for loop in policy.get("loops", []):
            a, b = map(expand, (loop["output"], loop["sense"]))
            if nets[a] == nets[b]:
                errors.append(["shorted-feedback", a, b])
            arc_pins = [a, b]
            if "via" in loop:
                last = a
                for r in loop["via"]:
                    pins = endpoints(roles[r])
                    hits = [p for p in pins if nets[p] == nets[last]]
                    if len(pins) != 2 or len(hits) != 1:
                        errors.append(["feedback-order", r, last])
                        break
                    require([last, hits[0]], "split-feedback")
                    arc_pins.extend(pins)
                    last = next(p for p in pins if p != hits[0])
                require([last, b], "split-feedback")
            for pin in () if "via" in loop else (a, b):
                group = [pin]
                for r in loop["parallel"]:
                    hits = [t for t in endpoints(roles[r]) if nets[t] == nets[pin]]
                    if len(hits) != 1:
                        errors.append(["feedback-role", r, pin])
                    group += hits
                require(group, "split-feedback")
            roots = set.union(*(physical[p] for p in arc_pins))
            atoms = [(u, v) for i, (u, v, *_) in zip(ids, lines) if i in roots]
            from orthogonal import extent

            area = extent(bounds(*pair) for pair in atoms) if atoms else None
            crosses = sum(ids[i] in roots or ids[j] in roots for i, j in xx)
            loops.append({"zone": z, "output": a, "sense": b, "region": area, "crossings": crosses})
        for row in policy.get("paths", []):
            for start, end in pairwise(row):

                def expand_end(t, roles=roles):
                    return endpoints(roles[t]) if t in roles else [expand(t)]

                shared = [(a, b) for a in expand_end(start) for b in expand_end(end) if nets[a] == nets[b]]
                if not shared:
                    errors.append(["no-common-terminal", start, end])
                for a, b in shared:
                    require([a, b], "split-path")
                    paths.append([a, b])
        for role, pin in policy.get("owners", {}).items():
            owner = expand(pin)
            owned = [k for k in endpoints(roles[role]) if nets[k] == nets.get(owner)]
            if not owned or plan.get("pinOwners", {}).get(roles[role]) != owner:
                errors.append(["owner-mismatch", roles[role], owner])
            else:
                require([owner, *owned], "owner-detached")
        for stage in policy.get("stages", []):
            if stage["kind"] == "pulls":
                choices = [endpoints(roles[r]) for r in stage["members"]]
                common = set.intersection(*({nets[t] for t in group} for group in choices))
                if len(common) != 1:
                    errors.append(["branch-domain", z])
                else:
                    require([k for group in choices for k in group if nets[k] in common], "split-rail")
    for chain in intent.get("paths", []):
        for a, b in pairwise(chain):
            u, v = plan["frames"][a]["rect"], plan["frames"][b]["rect"]
            if v[0] < u[0] and v[3] > u[1]:
                issues.append(["flow-reversal", a, b])
    issues += symmetric_channel(plan, intent.get("symmetryGroups", []), spec["intent"]["roles"])
    # Native wire names are drawn above or to the left of their baseline.
    for w in plan["wires"]:
        if not w["label"]:
            continue
        b = label_area(w)
        inner = (b[0] + 1, b[1] + 1, b[2] - 1, b[3] - 1)
        for a, t, n, z in edges(plan):
            if n != w["net"] and intersects(inner, bounds(a, t)):
                issues.append(["name-crossing", w["net"], n, b])
    for m in plan["marks"]:
        caption = flag_caption(m)
        if m["kind"].startswith("net_port"):
            x, y, X, Y = plan["frames"][m["zone"]]["rect"]
            a, b, c, d = caption
            margin = min(a - x, b - y, X - c, Y - d)
            if margin < 0:
                errors.append(["port-outside", m["net"], caption])
            elif margin < 4:
                issues.append(["port-margin", m["net"], caption])
        for a, b, n, z in edges(plan):
            if n != m["net"] and intersects(caption, bounds(a, b), -0.25):
                errors.append(["caption-on-wire", m["net"], n, caption])
    mark_quality = mark_readability(plan, {z for z, p in intent["zones"].items() if p.get("analogChain")},
                                    set(spec["intent"].get("strictRailGlyphZones", ())))
    errors.extend(mark_quality["errors"])
    blocked = [{"zone": k, "net": n, "reason": r} for k, n, r in plan["exceptions"]]
    return {
        "errors": errors,
        "markReadability": mark_quality,
        "warnings": issues,
        "loops": loops,
        "paths": paths,
        "exceptions": blocked,
        "channelDeviation": channel_deviation(plan),
        "crossings": len(xx),
        "locations": [locate(plan, i) for i in errors + issues],
    }
