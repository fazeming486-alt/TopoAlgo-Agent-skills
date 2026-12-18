"""Generate, inspect and rank measured candidates. No editor access."""

import hashlib
import importlib.util
from copy import deepcopy
from html import escape

from audit import compact, edges, merge_local_ports, review
from layout import branch_families
from live import dump, read


def load_recipe(root):
    cfg = importlib.util.spec_from_file_location("schematic_recipe", root / "scripts/recipe.py")
    recipe = importlib.util.module_from_spec(cfg)
    cfg.loader.exec_module(recipe)
    return recipe


def projected_text(p, texts, old):
    # Translate real bboxes from the closest available pose. Rotation changes require remeasurement.
    projected = []
    mapped = {c["designator"]: c for c in old["components"] if c["componentType"] == "part"}
    for v in texts.get("items", []):
        ref = v.get("designator")
        if not ref or ref not in mapped or v["key"] not in ("Name", "Designator"):
            continue
        a = next(item for item in p["parts"].values() if item["ref"] == ref)
        b = mapped[ref]
        if a["rotation"] != b["rotation"]:
            continue
        val = deepcopy(v)
        for k in val["bbox"]:
            axis = "x" if "X" in k else "y"
            val["bbox"][k] += a[axis] - b[axis]
        projected.append(val)
    return {"items": projected}


ORDER = [
    "errors",
    "exceptions",
    "markers",
    "crossings",
    "turns",
    "length",
    "channelDeviation",
    "negativeFill",
]


def channel_deviation(plan):
    inconsistent = 0
    for row in plan.get("channels", []):
        first = plan["parts"][row["ids"][0]]
        cols, (dx, dy) = row["columns"], row["step"]
        for i, key in enumerate(row["ids"]):
            t = plan["parts"][key]
            expected = (first["x"] + i % cols * dx, first["y"] - i // cols * dy, first["rotation"])
            inconsistent += int((t["x"], t["y"], t["rotation"]) != expected)
    return inconsistent


def score(p, r):
    turns = 0
    for a, b, n, z in edges(p):
        if a[1] != b[1]:
            continue
        for c, d, other, area in edges(p):
            if c[0] == d[0] and (other, area) == (n, z) and {a, b} & {c, d}:
                turns += 1
    spaces = []
    for z, f in p["frames"].items():
        members = [t["bbox"] for t in p["parts"].values() if t["zone"] == z]
        if members:
            x, y, X, Y = f["rect"]
            spaces.append(
                round(
                    (max(t[2] for t in members) - min(t[0] for t in members))
                    * (max(t[3] for t in members) - min(t[1] for t in members))
                    / ((X - x) * (Y - y)),
                    3,
                )
            )
    return [
        len(r["errors"]),
        len(r["warnings"]),
        len(p["marks"]) + len(r["labels"]),
        len(r["crossings"]),
        turns,
        r["length"],
        channel_deviation(p),
        -round(sum(spaces), 4),
    ]


def select(root, zone=None):
    spec = read(root / "design.json")
    measured = read(root / "evidence/measured.json")["result"]
    recipe = load_recipe(root)
    out = root / "output"
    out.mkdir(exist_ok=True)
    previous = read(out / "drawing.json") if zone else None
    if zone and zone not in previous["frames"]:
        raise KeyError(zone)
    ranked = []
    old = root / "evidence/arranged.json"
    metrics = root / "evidence/placed-text.json"
    data = read(old)["result"] if old.exists() else None
    text = read(metrics) if metrics.exists() else None
    for options in getattr(recipe, "CANDIDATES", [{}]):
        try:
            p = compact(recipe.build(spec, measured, **options))
            if zone:
                for key in ["wires", "marks", "exceptions", "groups", "channels"]:

                    def local(v, key=key, p=p):
                        if key == "exceptions":
                            return v[0] == zone
                        if key == "groups":
                            return p["parts"][v[0].rsplit(".", 1)[0]]["zone"] == zone
                        return v["zone"] == zone

                    p[key] = [v for v in previous.get(key, []) if not local(v)] + [
                        v for v in p.get(key, []) if local(v)
                    ]
                for k, t in previous["parts"].items():
                    if t["zone"] == zone:
                        continue
                    p["parts"][k] = t
                    if "pinOwners" in previous:
                        p["pinOwners"].pop(k, None)
                        if k in previous["pinOwners"]:
                            p["pinOwners"][k] = previous["pinOwners"][k]
                    p["frames"][t["zone"]] = previous["frames"][t["zone"]]
                    if k in previous["attrs"]:
                        p["attrs"][k] = previous["attrs"][k]
                    else:
                        p["attrs"].pop(k, None)
                    for name, v in previous["pins"].items():
                        if name.rsplit(".", 1)[0] == k:
                            p["pins"][name] = v
            projected = projected_text(p, text, data) if data and text else None
            p = merge_local_ports(p, projected, zone)
            r = review(spec, p, texts=projected)
            ranked.append(
                (
                    {
                        "params": options,
                        "portDecisions": p["portDecisions"],
                        "score": score(p, r),
                        "errors": r["errors"],
                        "warnings": r["warnings"],
                        "locations": r["locations"],
                        "projectedText": len(projected["items"]) if projected else 0,
                    },
                    p,
                )
            )
        except (ValueError, KeyError, StopIteration) as exc:
            ranked.append(({"params": options, "score": [999999], "errors": [str(exc)]}, None))
    ranked.sort(key=lambda a: a[0]["score"])
    best, winner = ranked[0] if ranked else (None, None)
    for item, _plan in ranked:
        if item["errors"]:
            item["decision"] = "rejected"
        elif item is best:
            item["decision"] = "selected"
        else:
            item["decision"] = "tie, later in recipe"
            for metric, chosen, value in zip(ORDER, best["score"], item["score"]):
                if chosen != value:
                    item["decision"] = {"metric": metric, "chosen": chosen, "alternative": value}
                    break
    dump(
        out / "candidates.json",
        {
            "order": ORDER,
            "branches": {
                z: branch_families(spec, z, (winner or {}).get("pinOwners"))
                for z in spec["intent"]["roles"]
            },
            "candidates": [r for r, p in ranked],
        },
    )
    if not ranked or ranked[0][0]["errors"]:
        raise ValueError("No legal layout. See candidates.json")
    result = ranked[0][1]
    result["targetSha256"] = hashlib.sha256((root / "design.json").read_bytes()).hexdigest()
    dump(out / "drawing.json", result)
    print("selected", ranked[0][0]["params"], ranked[0][0]["score"])
    return result


def preview(root, p, file=None):
    """Schematic review SVG, in raw coordinates, with annotations on hover."""
    x0, y0, x1, y1 = read(root / "design.json")["intent"]["sheet"]
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x0} {-y1} {x1 - x0} {y1 - y0}" font-family="Microsoft YaHei, sans-serif" font-size="7"><rect width="100%" height="100%" y="{-y1}" fill="#fffdf9"/>'
    ]

    def label(x, y, t, size=7):
        out.append(f'<text x="{x}" y="{-y}" font-size="{size}" fill="#214967">{escape(t)}</text>')

    def rect(b, color):
        x, y, X, Y = b
        out.append(
            f'<rect x="{x}" y="{-Y}" width="{X - x}" height="{Y - y}" fill="none" stroke="{color}" stroke-width=".7"/>'
        )

    for f in p["frames"].values():
        rect(f["rect"], "#99b1be")
        label(f["rect"][0] + 10, f["rect"][3] - 20, f["title"], 10)
    for t in p["parts"].values():
        rect(t["bbox"], "#b33230")
        label(t["bbox"][0], t["bbox"][3] + 3, t["ref"])
    for k, (x, y, angle) in p["pins"].items():
        out.append(f'<circle cx="{x}" cy="{-y}" r="1.4" fill="#922"><title>{escape(k)}</title></circle>')
    for (x, y), (X, Y), n, z in edges(p):
        out.append(f'<path d="M{x},{-y} L{X},{-Y}" stroke="#177850"><title>{escape(n)}</title></path>')
    for w in p["wires"]:
        if w["label"]:
            label(*w["points"][0], w["net"])
    for m in p["marks"]:
        label(m["x"] - 6, m["y"], m["net"])
    label(730, 100, "几何预览  /  符号和文字以 EDA 导图为准", 12)
    (file or root / "output/preview.svg").write_text("".join(out) + "</svg>", encoding="utf8")
