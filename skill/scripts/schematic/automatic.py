"""Pure intent planner. No Python recipe imports, no previous layouts in whole-page search."""

import json
from copy import deepcopy
from hashlib import sha256
from itertools import permutations

from audit import compact, merge_local_ports, review
from geometry import MARK_TEXT_CLEARANCE, annotation_layout, normalize, rectangle
from layout import box, intersects, topology
from live import dump, read
from motifs import Zone, solve_zone
from orthogonal import tick, up
from planner import preview, score


def signature(obj):
    return sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def inputs(root):
    spec = read(root / "design.json")
    intent = read(root / "intent.json")
    e = root / "evidence"
    measure = read(e / "measured.json")["result"]
    if spec.get("enclosedRefs") and (
        not (e / "enclosures.json").exists()
        or sorted(read(e / "enclosures.json")) != sorted(spec["enclosedRefs"])
    ):
        raise ValueError(
            "Required selection SVG missing or incomplete. See handoff.json and skill/intent.md"
        )
    if (e / "enclosures.json").exists():
        from enclosure import bind_profiles

        bind_profiles(e, measure)
    from unit_view import symbol_view, text_view

    measure = symbol_view(spec, measure)
    sizes, shapes = normalize(measure, text_view(spec, measure, read(e / "metrics.json")))
    geo = read(e / "sheet.json")["result"]
    it = spec["intent"]
    if (
        list(box(geo["sheet"]["bbox"])) != it["sheet"]
        or [list(box(k["bbox"])) for k in geo["keepouts"] if k["hard"]] != it["keepouts"]
    ):
        raise ValueError("sheet evidence differs from design")
    return prepared_inputs(spec, intent, measure, sizes, shapes)


def prepared_inputs(spec, intent, measure, sizes, shapes):
    """Shared intent validation for live measurement and normalized offline cards."""
    it = spec["intent"]
    if set(intent) - {"zones", "paths", "symmetryGroups", "railDomains", "interfaces", "instances"} or set(
        intent["zones"]
    ) != set(it["roles"]):
        raise ValueError("zone inventory")
    if any(t.get("stages") for t in intent["zones"].values()):
        from structures import validate

        validate(spec, intent)
    for z, d in intent["zones"].items():
        if set(d) - {
            "title",
            "core",
            "mainPath",
            "parallelGroups",
            "feedback",
            "owners",
            "channels",
            "switch",
            "ldo",
            "stages",
            "direction",
            "loops",
            "paths",
            "railDomains",
            "interfaces",
            "symmetryGroups",
            "bridge",
            "hbridge",
            "channelArray",
            "analogChain",
            "series_parallel",
            "fanout",
        }:
            raise ValueError(("intent fields", z))
        if d.get("switch") and set(d["switch"]) != {"device", "supplySeries", "controlSeries", "pullDown"}:
            raise ValueError("switch fields")
        roles = it["roles"][z]
        owners = d.get("owners", {})
        if any(r not in roles or p.rsplit(".", 1)[0] not in roles for r, p in owners.items()):
            raise ValueError(("owner roles", z))
        if not isinstance(d.get("core"), list) or not isinstance(d.get("title"), str):
            raise TypeError(("zone core must be a list and title must be a string", z))
        if any(r not in roles for r in d["core"]) or (
            len(d["core"]) > 2 and not d.get("stages") and not d.get("bridge") and not d.get("hbridge") and not d.get("channelArray") and not d.get("analogChain")
        ):
            raise ValueError(("core roles", z))
        if (
            not d["core"]
            and not d.get("stages")
            and set(d) - {"title", "core", "channels", "parallelGroups", "series_parallel"}
        ):
            raise ValueError(("passive bank roles", z))
        if set(d.get("feedback", {})) - {"sense", "upper", "lower"}:
            raise ValueError("feedback")

        def names(obj):
            if isinstance(obj, dict):
                for value in obj.values():
                    names(value)
            elif isinstance(obj, list):
                for value in obj:
                    names(value)
            elif not isinstance(obj, (str, bool)):
                raise TypeError("only role and pin names allowed")

        names(d)
    return spec, intent["zones"], measure, sizes, shapes


def local_spec(spec, z):
    s = deepcopy(spec)
    ids = set(s["intent"]["roles"][z].values())
    s["intent"].update(sheet=[-10000, -10000, 10000, 10000], keepouts=[])
    s["intent"]["pinOwners"] = {k: v for k, v in s["intent"].get("pinOwners", {}).items() if k in ids}
    explicit = s["intent"].get("connectionIntent")
    if explicit is not None:
        explicit["local"] = [row for row in explicit["local"]
                             if all(k.rsplit(".", 1)[0] in ids for k in row["pins"])]
        explicit["ports"] = [row for row in explicit["ports"] if row["pin"].rsplit(".", 1)[0] in ids]
    c = s["connectivity"]
    c["components"] = [p for p in c["components"] if p["id"] in ids]
    c["connections"] = [p for p in c["connections"] if p["componentId"] in ids]
    return s


def physical_metrics(spec, plan, z, policy):
    nets = topology(spec)

    def separation(p, q):
        a, b = plan["pins"][p], plan["pins"][q]
        return abs(a[0] - b[0]) + abs(a[1] - b[1])

    owners = plan["pinOwners"]
    distances = {
        k: min(separation(pin, q) for q in nets if q.rsplit(".", 1)[0] == k and nets[q] == nets[pin])
        for k, pin in owners.items()
    }
    fb = policy.get("feedback")
    length = 0
    if fb:
        role, number = fb["sense"].rsplit(".", 1)
        net = nets[spec["intent"]["roles"][z][role] + "." + number]
        for w in plan["wires"]:
            if w["net"] == net:
                a, b = w["points"]
                length += abs(a[0] - b[0]) + abs(a[1] - b[1])
    return {"feedbackLength": length, "ownedPinDistance": distances, "requiredGroups": len(plan["groups"])}


def local_candidates(spec, measure, sizes, shapes, z, intent, log, variants=range(4)):
    sub = local_spec(spec, z)
    found = {}
    for v in variants:
        rec = {"zone": z, "variant": v}
        log.append(rec)
        try:
            engine = Zone(sub, measure, shapes, z, intent, v)
            decision = spec["intent"].get("agentLayout", {}).get("zones", {}).get(z, {})
            if decision.get("draw"):
                from agent_layout import draw
                p = draw(engine, decision, sizes)
            else:
                p = solve_zone(engine)
            if z in spec["intent"].get("clearRailGlyphZones", ()):
                from rail_glyph_clearance import clearance

                p, repairs = clearance(p)
                rec["railGlyphRepairs"] = repairs
            p = compact(p)
            p["frames"][z] = {"rect": sub["intent"]["sheet"], "title": intent["title"]}
            if decision.get("draw"):
                p["portDecisions"] = []
            else:
                p = merge_local_ports(p)
            if z in spec["intent"].get("strictRailGlyphZones", ()):
                from rail_glyph_reroute import repair

                p, rec["strictRailGlyphRepairs"] = repair(p, {z})
            if spec["intent"].get("frameStyle"):
                from readability import ensure_names

                ensure_names(p)
            key = signature([p["parts"], p["wires"]])
            if key in found:
                rec["duplicate"] = found[key]["variant"]
                continue
            rect = annotation_layout(
                p,
                sizes,
                separate_captions=bool(intent.get("stages")) and len(intent["core"]) > 1,
                mark_text_clearance=MARK_TEXT_CLEARANCE if intent.get("analogChain") or decision.get("draw") else 0,
            )
            if intent.get("stages") or spec["intent"].get("framing") == "content":
                from geometry import flag_caption
                from orthogonal import extent

                a, b, c, e = extent([rect] + [flag_caption(mark) for mark in p["marks"]])
                rect = [-up(-a), -up(-b), up(c), up(e)]
            if spec["intent"].get("frameStyle"):
                from readability import place_notes

                a, b, c, e = place_notes(p, spec, rect)
                rect = [-up(-a), -up(-b), up(c), up(e)]
            report = review(sub, p, texts={"items": p["predicted"]})
            if decision:
                from design_intent import check_zone
                report["errors"].extend(check_zone(decision, p))
            rec.update(
                rect=rect,
                errors=report["errors"],
                locations=report["locations"],
                score=score(p, report),
                ports=p["portDecisions"],
                physical=physical_metrics(sub, p, z, intent),
            )
            if report["errors"]:
                continue
            agent = spec["intent"].get("agentLayout", {})
            if agent.get("compact"):
                from page_links import trim_inputs
                rect = trim_inputs(agent, z, p, rect)
                rec["rect"] = rect
            w = max(
                rect[2] - rect[0] + (35 if spec["intent"].get("framing") == "content" else 20),
                up(len(intent["title"]) * 12 + 45),
            )
            h = rect[3] - rect[1] + (50 if spec["intent"].get("framing") == "content" else 30)
            found[key] = {**rec, "w": w, "h": h, "plan": p}
        except (ValueError, KeyError, StopIteration, IndexError) as exc:
            rec["errors"] = [str(exc)]
    return sorted(found.values(), key=lambda r: r["score"])[:12]


def groups_in_order(order):
    # Canonical row partition. Permuting rows is useful for the title block cut-out.
    if not order:
        yield []
        return
    for j in range(1, len(order) + 1):
        for rest in groups_in_order(order[j:]):
            yield [order[:j]] + rest


def distribute(spare, weights):
    total = sum(weights)
    result = [int(spare * w / total // 5 * 5) for w in weights]
    for i in range((spare - sum(result)) // 5):
        result[i % len(result)] += 5
    return result


def pack(spec, choices):
    a, b, c, d = spec["intent"]["sheet"]
    gap, margin = 10, 25
    left, right = a + margin, c - margin
    top, bottom = d - margin, b + margin
    keep = spec["intent"]["keepouts"]
    cut = max([bottom] + [up(t[3]) + 5 for t in keep])
    narrow = min([right] + [int(t[0] // 5) * 5 - 5 for t in keep])
    order = list(choices)
    ranked = []
    # Enumerate permutations for small pages, bound expansion on larger pages.
    orders = (
        permutations(order)
        if len(order) <= 6
        else [tuple(order), tuple(sorted(order, key=lambda z: -choices[z]["w"]))]
    )
    for sequence in orders:
        changes = sum(abs(i - order.index(k)) for i, k in enumerate(sequence))
        for rows in groups_in_order(sequence):
            heights = [max(choices[z]["h"] for z in row) for row in rows]
            widths = [sum(choices[z]["w"] for z in row) + gap * (len(row) - 1) for row in rows]
            if sum(heights) + gap * (len(rows) - 1) > top - bottom or max(widths) > right - left:
                continue
            for inset in range(min(len(rows), 2) + 1) if keep else [0]:
                full = len(rows) - inset
                if any(w > narrow - left for w in widths[full:]):
                    continue
                h1 = top - cut - gap * full if keep else top - bottom - gap * (full - 1)
                h2 = cut - bottom - gap * (inset - 1)
                if sum(heights[:full]) > h1 or sum(heights[full:]) > h2:
                    continue
                if not full:
                    continue
                slack1 = distribute(h1 - sum(heights[:full]), heights[:full])
                slack2 = distribute(h2 - sum(heights[full:]), heights[full:]) if inset else []
                rects = {}
                y = top
                for j, row in enumerate(rows):
                    end = narrow if j >= full else right
                    slack = distribute(end - left - widths[j], [choices[z]["w"] for z in row])
                    x = left
                    dy = heights[j] + (slack1 + slack2)[j]
                    for i, z in enumerate(row):
                        w = choices[z]["w"] + slack[i]
                        rects[z] = [x, y - dy, x + w, y]
                        x += w + gap
                    y -= dy + gap
                if any(intersects(r, k) for r in rects.values() for k in keep):
                    continue
                unused = sum(
                    abs((q[2] - q[0]) / choices[k]["w"] - (q[3] - q[1]) / choices[k]["h"])
                    for k, q in rects.items()
                )
                ranked.append((changes + unused + int(bool(keep) and not inset) * 3, rects))
    return sorted(ranked, key=lambda r: r[0])[:4]


def assemble(choices, rects, zones, previous=None, shifts=None, horizontal=None):
    out = {k: {} for k in ("parts", "pins", "frames", "attrs", "pinOwners")}
    out.update(
        {
            k: []
            for k in ("wires", "marks", "groups", "channels", "exceptions", "predicted", "portDecisions")
        }
    )
    out["notes"] = []
    for j, (z, intent) in enumerate(zones.items(), 1):
        if z not in choices:
            old = previous
            ids = {k for k, t in old["parts"].items() if t["zone"] == z}
            refs = {old["parts"][k]["ref"] for k in ids}
            out["frames"][z] = old["frames"][z]
            out["notes"].extend(v for v in old.get("notes", []) if v["zone"] == z)
            for k in ("parts", "attrs", "pinOwners", "pins"):
                out[k].update(
                    {i: v for i, v in old[k].items() if (i.rsplit(".", 1)[0] if k == "pins" else i) in ids}
                )
            for k in ("wires", "channels", "marks", "portDecisions"):
                out[k].extend(v for v in old[k] if v["zone"] == z)
            out["groups"].extend(v for v in old["groups"] if v[0].rsplit(".", 1)[0] in ids)
            out["predicted"].extend(v for v in old["predicted"] if v["designator"] in refs)
            out["exceptions"].extend(v for v in old["exceptions"] if v[0] == z)
            continue
        local = choices[z]
        p = deepcopy(local["plan"])
        x, y, X, Y = rects[z]
        a, b, c, d = local["rect"]
        dx = tick((x + X - a - c) / 2) + (horizontal or {}).get(z, 0)
        dy = tick((y + Y - b - d - 20) / 2) + (shifts or {}).get(z, 0)

        def pt(v, dx=dx, dy=dy):
            return [v[0] + dx, v[1] + dy, *v[2:]]

        def shiftrect(r):
            return pt(r[:2]) + pt(r[2:])

        for k, t in p["parts"].items():
            t["bbox"] = (
                [round(coord, 6) for coord in shiftrect(t["bbox"])]
                if "notes" in p
                else shiftrect(t["bbox"])
            )
        for t in list(p["parts"].values()) + p["marks"]:
            t["x"] += dx
            t["y"] += dy
        for t in p.setdefault("notes", []):
            t["rect"] = shiftrect(t["rect"])
        for t in p["predicted"]:
            t["bbox"] = rectangle(shiftrect(box(t["bbox"])))
        for attrs in p["attrs"].values():
            for k in attrs:
                attrs[k] = pt(attrs[k])
        for k in p["pins"]:
            p["pins"][k] = pt(p["pins"][k])
        for w in p["wires"]:
            w["points"] = [pt(q) for q in w["points"]]
        for item in p["portDecisions"]:
            item["tips"] = [pt(q) for q in item["tips"]]
        p["frames"][z] = {"title": f"{j:02}   " + intent["title"], "rect": rects[z]}
        for k, v in out.items():
            if isinstance(v, list):
                v.extend(p[k])
            else:
                v.update(p[k])
    if not out["notes"]:
        out.pop("notes")
    return out


def plan_auto(root, zone=None, pick=None, *, prepared=None, cached=None):
    spec, zones, measure, sizes, shapes = inputs(root) if prepared is None else prepared
    semantic = bool(spec["intent"].get("frameStyle"))
    composition = semantic or any(z.get("stages") for z in zones.values())
    intent = read(root / "intent.json")
    out = root / "output"
    out.mkdir(exist_ok=True)
    log = {"mode": "auto", "local": [], "candidates": []}
    if composition:
        from anatomy import decompose

        log["decomposition"] = decompose(spec)
    digest = sha256((root / "design.json").read_bytes()).hexdigest()
    if digest != (root / "evidence/design.sha256").read_text().strip():
        raise ValueError("frozen design changed")
    previous = read(out / "drawing.json") if zone else None
    if zone and (zone not in zones or previous["targetSha256"] != digest):
        raise ValueError("zone or electrical target changed")

    def reject(reason):
        log["failure"] = reason
        dump(out / "candidates.json", log)
        raise ValueError(reason)

    beam = [{}]
    for z in [zone] if zone else zones:
        if cached and z in cached:
            variants, attempts = cached[z]
            log["local"].extend(attempts)
        else:
            variants = local_candidates(spec, measure, sizes, shapes, z, zones[z], log["local"])
        if not variants:
            reject("no feasible local layout: " + z)

        def rank(item):
            return [sum(s) for s in zip(*(q["score"] for q in item.values()))]

        beam = sorted([{**partial, z: v} for partial in beam for v in variants], key=rank)[:24]
    results = []
    pack_cache = {}
    for combo in beam:
        if zone:
            rects = previous["frames"][zone]["rect"]
            packs = (
                [(0, {zone: rects})]
                if combo[zone]["w"] <= rects[2] - rects[0] and combo[zone]["h"] <= rects[3] - rects[1]
                else []
            )
        else:
            if spec["intent"].get("agentLayout", {}).get("layout"):
                from design_intent import place_page
                packs = place_page(spec, combo)
            elif spec["intent"].get("framing") == "content":
                from partition import adaptive_partition, content_partition

                sizes_key = tuple((z, v["w"], v["h"]) for z, v in combo.items())
                if sizes_key not in pack_cache:
                    packs = content_partition(spec, combo) or adaptive_partition(spec, combo)
                    if not packs and spec["intent"].get("frameStyle"):
                        tight = {k: dict(row, w=row["w"] - 20, h=row["h"] - 20) for k, row in combo.items()}
                        for method in (adaptive_partition, pack):
                            packs = method(spec, tight)
                            if packs:
                                break
                        packs = [(cost + 2, bb) for cost, bb in packs]
                    pack_cache[sizes_key] = packs
                packs = pack_cache[sizes_key]
            elif any(q.get("stages") for q in zones.values()):
                from partition import adaptive_partition

                packs = adaptive_partition(spec, combo)
            else:
                packs = pack(spec, combo)
        for cost, rects in packs:
            fb = sum(t["physical"]["feedbackLength"] for t in combo.values())
            owners = sum(sum(t["physical"]["ownedPinDistance"].values()) for t in combo.values())
            results.append((rank(combo)[:5] + [round(cost, 4), fb, owners] + rank(combo)[5:], combo, rects))
    log["search"] = {
        "beam": len(beam),
        "feasible": len(results),
        "areas": {k: [v["w"], v["h"]] for k, v in beam[0].items()},
    }
    if not results:
        reject("insufficient space: " + str(log["search"]["areas"]))
    chosen = []
    ranked = sorted(results, key=lambda v: v[0])
    unique, more, structures = [], [], set()
    for candidate in ranked:
        arrangement = (
            (tuple(candidate[2]), tuple(signature(q["policy"]) for q in candidate[1].values()))
            if cached
            else tuple(candidate[2])
        )
        if arrangement in structures or len(unique) >= 3:
            more.append(candidate)
        else:
            unique.append(candidate)
            structures.add(arrangement)
    log["search"]["distinctOrders"] = len(structures)
    shortlist = sorted(unique + more[: 6 - len(unique)], key=lambda v: v[0])
    for metrics, combo, rects in shortlist:
        if cached:
            zones = {k: q["policy"] for k, q in combo.items()}
            intent = dict(intent, zones=zones)
        agent = spec["intent"].get("agentLayout", {})
        if "sections" in agent:
            from page_links import alignment, connect, horizontal_offsets

            if zone:
                reject("section links require a whole-sheet solve")
            try:
                p = assemble(combo, rects, zones, shifts=alignment(agent, combo, rects),
                             horizontal=horizontal_offsets(agent, combo, rects))
                p["interfaceOptions"] = connect(agent, p)
            except ValueError as exc:
                log["candidates"].append({"errors": [["page-links", str(exc)]], "rects": rects})
                continue
        else:
            p = assemble(combo, rects, zones, previous)
        if spec["intent"].get("frameStyle") and "sections" not in agent:
            style = spec["intent"]["frameStyle"]
            for key, f in p["frames"].items():
                f["outline"] = style == "boxed" or (
                    style == "mixed"
                    and not (zones[key].get("loops") or zones[key].get("feedback") or len(zones) == 1)
                )
            if not zone:
                from readability import join_interfaces

                old = deepcopy(p)
                decisions = join_interfaces(spec, p)
                if any(v["decision"] == "joined" for v in decisions):
                    from atlas import reconcile
                    from visual import evaluate

                    try:
                        reconcile(spec, {"page": p})
                        if (
                            review(spec, p, texts={"items": p["predicted"]})["errors"]
                            or evaluate(spec, intent, p)["errors"]
                        ):
                            raise ValueError("hard checks")
                    except ValueError:
                        p = old
                        for v in decisions:
                            if v["decision"] == "joined":
                                v["decision"] = "rejected by audit"
                p["interfaceOptions"] = decisions
        r = review(spec, p, texts={"items": p["predicted"]})
        if "agentLayout" in spec["intent"]:
            from design_intent import check_page
            r["errors"].extend(check_page(spec["intent"]["agentLayout"], p))
        if "sections" in agent:
            # The local totals still include both names and omit the new conductors.
            page_score = score(p, r)
            metrics = page_score[:5] + metrics[5:8] + page_score[5:]
        if composition:
            from visual import evaluate

            quality = evaluate(spec, intent, p)
            r["errors"].extend(quality["errors"])
            r["locations"].extend(quality["locations"])
            metrics = (
                metrics[:1]
                + [
                    len(quality["warnings"]),
                    quality["channelDeviation"],
                    sum(loop["crossings"] for loop in quality["loops"]),
                ]
                + metrics[1:]
            )
        if semantic:
            from atlas import reconcile
            from readability import path_metrics

            try:
                reconcile(spec, {"page": p})
            except ValueError as exc:
                r["errors"].append(["electrical", str(exc)])
            reading = path_metrics(spec, p, intent)
            metrics = (
                metrics[:4]
                + [reading["extraIslands"], reading["reversals"]]
                + metrics[4:9]
                + [reading["peakDensity"], reading["parallelExcess"]]
                + metrics[9:]
            )
        rec = {
            "variants": {k: v["variant"] for k, v in combo.items()},
            "rects": rects,
            "rank": metrics,
            "score": score(p, r),
            "errors": r["errors"],
            "locations": r["locations"],
            "warnings": r["warnings"],
        }
        if composition:
            rec["visual"] = quality
        if cached:
            rec["policies"] = zones
            rec["methods"] = {k: q["method"] for k, q in combo.items()}
        if semantic:
            rec["reading"] = reading
            rec["interfaces"] = p.get("interfaceOptions", [])
        log["candidates"].append(rec)
        if not r["errors"]:
            index = len(chosen)
            p.update(mode="auto", targetSha256=digest, intentSha256=signature(zones), candidate=index)
            rec["candidate"] = index
            chosen.append(p)
            dump(out / f"candidate-{index}.json", p)
            preview(root, p, out / f"candidate-{index}.svg")
    if len(structures) < 3:
        log["structureLimit"] = (
            "Frame and keep-out constraints left " + str(len(structures)) + " distinct zone orders"
        )
    if len(chosen) < 3:
        log["limit"] = "retained feasible combinations after hard checks: " + str(len(chosen))
    if composition and chosen:
        valid = [q for q in log["candidates"] if "candidate" in q]
        pairs = sorted(zip(valid, chosen), key=lambda x: x[0]["rank"])
        chosen = []
        for j, (q, t) in enumerate(pairs):
            q["candidate"] = t["candidate"] = j
            t["intentSha256"] = (
                signature(dict(intent, zones=q["policies"])) if cached else signature(intent)
            )
            chosen.append(t)
            dump(out / f"candidate-{j}.json", t)
            preview(root, t, out / f"candidate-{j}.svg")
    i = 0 if pick is None else pick
    if not 0 <= i < len(chosen):
        reject("no legal candidate at requested index")
    p = chosen[i]
    log["selected"] = i
    log["order"] = [
        "errors",
        "exceptions",
        "markers",
        "crossings",
        "turns",
        "pageOrderAndBalance",
        "feedbackLength",
        "ownedPinDistance",
        "length",
        "channelDeviation",
        "negativeFill",
    ]
    if composition:
        log["order"][1:1] = ["visualWarnings", "inconsistentChannels", "loopCrossings"]
    if semantic:
        log["order"][4:4] = ["extraIslands", "flowReversals"]
        log["order"][11:11] = ["peakDensity", "parallelExcess"]
    winner = next(v for v in log["candidates"] if v.get("candidate") == i)
    if cached:
        dump(root / "intent.json", dict(intent, zones=winner["policies"]))
    for rec in log["candidates"]:
        rec["decision"] = (
            "rejected"
            if rec["errors"]
            else "selected"
            if rec is winner
            else next(
                (name for name, x, y in zip(log["order"], winner["rank"], rec["rank"]) if x != y),
                "stable tie",
            )
        )
    dump(out / "candidates.json", log)
    dump(out / "drawing.json", p)
    preview(root, p)
    print("selected", i, "of", len(chosen), winner["score"], winner["rects"], flush=True)
    return p


def verification_inputs(folder):
    """The verification phase may be embedded in apply. Pair the reads preceding sch check."""
    checks = sorted(folder.glob("[0-9][0-9][0-9]-check.json"))
    if not checks:
        raise ValueError("no host check in evidence")
    seq = int(checks[-1].name.split("-")[0])
    return folder / f"{seq - 2:03}-list.json", folder / f"{seq - 1:03}-schematic.visible_text.bboxes.json"


def compare_snapshot(root, plan):
    """Offline changes from a documented native read. Never use this to authorize deletion."""
    from audit import covered, edges, native_lines

    report = root / "output/verify.json"
    source = (
        verification_inputs(root / read(report)["source"])[0]
        if report.exists()
        else root / "evidence/measured.json"
    )
    snapshot = read(source)
    c = snapshot["context"]
    ir = read(root / "design.json")["connectivity"]
    if (c["projectUuid"], c["documentUuid"]) != (ir["projectId"], ir["documentId"]):
        raise ValueError("foreign snapshot")
    from unit_view import symbol_view

    data = symbol_view(read(root / "design.json"), snapshot["result"])
    parts = {t["designator"]: t for t in data["components"] if t["componentType"] == "part"}
    moved = [
        t["ref"]
        for t in plan["parts"].values()
        if t["ref"] not in parts
        or bool(parts[t["ref"]].get("mirror")) != bool(t.get("mirror"))
        or any(parts[t["ref"]][k] != t[k] for k in ("x", "y", "rotation"))
    ]
    attrs = {
        (a["ParentPrimitiveId"], a["Key"]): (a["X"], a["Y"]) for a in data["pagePrimitives"]["attributes"]
    }
    text = []
    for k, fields in plan["attrs"].items():
        ref = plan["parts"][k]["ref"]
        for key, xy in fields.items():
            if ref in parts and attrs.get((parts[ref]["primitiveId"], key)) != tuple(xy):
                text.append(ref + "." + key)

    def flags(items):
        return {(m["net"], m["x"], m["y"], m["rotation"]) for m in items}

    old = flags(c for c in data["components"] if c["componentType"] in ("netport", "netflag"))
    new = flags(plan["marks"])
    lines = native_lines(data)
    target = edges(plan)
    return {
        "source": source.relative_to(root).as_posix(),
        "placeOrMove": moved,
        "attributes": text,
        "missingRuns": sum(not covered(a, b, lines) for a, b, *_ in target),
        "extraWireIds": sorted({k for a, b, _, k in lines if not covered(a, b, target)}),
        "missingFlags": sorted(new - old),
        "extraFlags": sorted(old - new),
    }
