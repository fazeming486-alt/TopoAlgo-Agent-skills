"""Recover the observed partition from pin contacts and visible marks. Never use routing hints as evidence."""

from collections import defaultdict

from audit import edges, islands
from layout import on
from live import dump, read


def contacts(drawings, expected, identities=None, rails=()):
    rows = {}
    actual = defaultdict(list)
    zones = defaultdict(set)
    observed = []
    crosses = []
    required = []
    for page, d in drawings.items():
        lines = edges(d)
        if any(a == b or (a[0] != b[0] and a[1] != b[1]) for a, b, *_ in lines):
            raise ValueError(("degenerate or diagonal wire", page))
        ids, xx = islands(lines)

        def touch(pt):
            return {i for i, (a, b, *_) in zip(ids, lines) if on(pt, a, b)}

        def physical(k):
            ref, pin = k.rsplit(".", 1)
            return ref.split("@")[0].split("__")[0] + "." + pin

        labels = defaultdict(list)
        for pt, n in [(w["points"][0], w["net"]) for w in d["wires"] if w.get("label")] + [
            ((m["x"], m["y"]), m["net"]) for m in d["marks"]
        ]:
            owners = touch(pt)
            if len(owners) != 1 or not n or n.startswith(("$", "!")):
                raise ValueError(("invalid name", page, n, pt))
            labels[next(iter(owners))].append(n)
        pins = defaultdict(list)
        for k, pt in d["pins"].items():
            q = physical(k)
            if q in rows or q not in expected:
                raise ValueError(("duplicate or foreign pin", q))
            hits = touch(pt[:2])
            n = expected[q]
            if len(hits) != int(not n.startswith("!")):
                raise ValueError(("contact", q, n, pt))
            if hits:
                i = next(iter(hits))
                pins[i].append(q)
            rows[q] = dict(
                page=page,
                symbol=k.rsplit(".", 1)[0],
                point=pt[:2],
                target=n,
                observed=n if not hits else None,
                island=None,
            )
        nets = {}
        for i in sorted(set(ids)):
            pp = sorted(pins[i])
            if not pp or len(labels[i]) > 1:
                raise ValueError(("unbound or multiply named island", page, i, pp, labels[i]))
            name = labels[i][0] if labels[i] else None
            alias = expected[pp[0]]
            if (name is None and not alias.startswith("$")) or (name is not None and name != alias):
                raise ValueError(("wrong or missing visible name", pp, name, alias))
            if alias.startswith("$") and actual[alias]:
                raise ValueError(("split anonymous island", alias, pp))
            if any(expected[q] != alias for q in pp):
                raise ValueError(("short", page, pp))
            tag = f"{page}:{i}"
            for q in pp:
                rows[q].update(observed=alias, island=tag)
            observed.append(dict(id=tag, net=alias, visible=name, pins=pp))
            actual[alias].extend(pp)
            zones[alias].add(page)
            nets[i] = alias
        for i, j in xx:
            a, b = lines[i][:2]
            u, v = lines[j][:2]
            crosses.append(
                dict(
                    page=page,
                    point=[a[0], u[1]] if a[0] == b[0] else [u[0], a[1]],
                    nets=[nets[ids[i]], nets[ids[j]]],
                )
            )
        for g in d.get("groups", []):
            group = [physical(x) for x in g]
            if not group or len({rows[q]["island"] for q in group}) != 1 or not rows[group[0]]["island"]:
                raise ValueError(("required contact broken", page, group))
            required.append(dict(page=page, pins=group))
    if set(rows) != set(expected):
        raise ValueError(("missing terminals", sorted(set(expected) - set(rows))[:12]))
    for k, v in rows.items():
        if not v["island"] and v["target"] in ("!NC", "!OPEN"):
            v["observed"] = "no-contact"
    from series_parallel import audit_series_parallel

    sp_audit = audit_series_parallel(expected, rows, rails=rails)
    return dict(
        requiredGroups=required,
        physicalIslands=observed,
        electricalNets={k: sorted(v) for k, v in actual.items()},
        crossPageLinks={k: sorted(v) for k, v in zones.items() if len(v) > 1},
        seriesChains=sp_audit["seriesChains"],
        parallelGroups=sp_audit["parallelGroups"],
        pinComparison=rows,
        crossings=crosses,
        identities=identities or {},
        status="offline_pass",
        liveVerified=False,
    )


def legacy(root, c, r):
    p = read(root / r["run"] / "output/drawing.json")
    report = contacts(
        {"sheet": p},
        c.physical_pins,
        {k: [v["deviceUuid"], v["libraryUuid"], v["footprint"], v["value"]] for k, v in c.cards.items()},
        rails=c.source.get("rails", ()),
    )
    if "agentLayout" in c.spec["intent"]:
        from design_intent import check_page

        failures = check_page(c.spec["intent"]["agentLayout"], p)
        if failures:
            raise ValueError(("agent placement", failures))
        requested = c.source.get("connectionIntent", {}).get("local", [])
        groups = c.spec["intent"].get("connectionIntent", {}).get("local", [])
        verified = []
        for i, group in enumerate(groups):
            pins = [k.split("__")[0] + "." + k.rsplit(".", 1)[1] if "__" in k else k for k in group["pins"]]
            hits = {report["pinComparison"][k]["island"] for k in pins}
            if len(hits) != 1 or None in hits:
                raise ValueError(("broken physical constraint", pins))
            verified.append(
                dict(
                    pins=pins,
                    net=group["net"],
                    island=next(iter(hits)),
                    source="connectionIntent" if i < len(requested) else "designIntent",
                )
            )
        report["agentReview"] = dict(
            local=verified, violations=failures, decisions=c.analysis["designIntent"].get("zones", {})
        )
        agent = c.spec["intent"]["agentLayout"]
        if "sections" in agent:
            links = []
            for link in agent["links"]:
                hits = {report["pinComparison"][k]["island"] for k in link["pins"]}
                if len(hits) != 1 or None in hits:
                    raise ValueError(("broken adjacent connection", link["pins"]))
                links.append(dict(link, island=next(iter(hits))))
            report["agentReview"].update(links=links, sections=agent["sections"])
    report.update(
        warnings=r["inventory"]["warnings"],
        owners=p.get("pinOwners", {}),
        geometry={k: p[k] for k in ("parts", "wires", "marks", "attrs", "frames")},
    )
    return report


def diff(a, b):
    def changes(one, two):
        return sorted(k for k in set(one) | set(two) if one.get(k) != two.get(k))

    def projection(rep):
        return {k: v["target"] for k, v in rep["pinComparison"].items()}

    def identities(rep):
        return {k: v[:-1] for k, v in rep["identities"].items()}

    def values(rep):
        return {k: v[-1] for k, v in rep["identities"].items()}

    return dict(
        pins=changes(projection(a), projection(b)),
        identity=changes(identities(a), identities(b)),
        parameters=changes(values(a), values(b)),
        geometryChanged=a["geometry"] != b["geometry"],
        ownershipChanged=a["owners"] != b["owners"] or a["warnings"] != b["warnings"],
        firstWarnings=a["warnings"],
        secondWarnings=b["warnings"],
    )


def export(root, report, baseline=None):
    if baseline is not None:
        report["comparison"] = diff(baseline, report)
    dest = root / "report"
    dest.mkdir(exist_ok=True)
    dump(dest / "check.json", {k: v for k, v in report.items() if k != "geometry"})
    lines = [
        "# 离线端子核对",
        "",
        report["status"] + " · 未实绘。断开状态按目标及图面标志核对。匿名名称仅用于索引。",
        "",
    ]
    if "agentReview" in report:
        groups = report["agentReview"]["local"]
        lines += [f"## 已按引脚接触复核的局部实线 · {len(groups)} 条（包含重叠要求）", ""]
        lines.extend(f"- {g['source']} · {g['net']} · {', '.join(g['pins'])} → {g['island']}" for g in groups)
        lines.append("")
        links = report["agentReview"].get("links", [])
        if links:
            lines += [f"## 已按真实线岛复核的跨区直连 · {len(links)} 条", ""]
            lines.extend(f"- {g['net']} · {' ↔ '.join(g['pins'])} → {g['island']}" for g in links)
            lines.append("")
    for key in ["comparison", "warnings", "pending", "boundary"]:
        if key in report:
            lines += ["## " + key, "", str(report[key]), ""]
    lines += ["## 逐脚核对", "", "|物理脚|页|目标|实线重建|线岛|", "|---|---|---|---|---|"]
    for k, v in sorted(report["pinComparison"].items()):
        lines.append(
            "| "
            + " | ".join(
                str(x).replace("|", "\\|") for x in (k, v["page"], v["target"], v["observed"], v["island"])
            )
            + " |"
        )
    for k, title in [
        ("physicalIslands", "实线岛"),
        ("requiredGroups", "直连要求（可重叠）"),
        ("seriesChains", "串联链审查"),
        ("parallelGroups", "并联组审查"),
        ("electricalNets", "电气网络"),
        ("crossPageLinks", "跨页连接"),
        ("crossings", "无接点交叉"),
    ]:
        data = report[k]
        lines += ["", "## " + title + f" · {len(data)}", ""]
        lines.extend("- " + str(x) for x in (data.items() if isinstance(data, dict) else data))
    (dest / "check.md").write_text("\n".join(lines), encoding="utf8")
    return dict(
        report="report/check.json",
        markdown="report/check.md",
        counts={
            k: len(report[k])
            for k in (
                "pinComparison",
                "electricalNets",
                "physicalIslands",
                "requiredGroups",
                "crossPageLinks",
            )
        },
        **({"comparison": report["comparison"]} if "comparison" in report else {}),
    )
