"""Check native strict DRC independently, including hosts that return nonzero for warnings."""

import argparse
from pathlib import Path

from board import pages_for
from execute import check_positions
from live import Session, dump, read


def strict(root):
    s = Session(root)
    s.guard()
    plan = read(root / "output/drawing.json")
    s.run("doc", "open", s.doc, raw=True)
    d = s.observe(identity=True)
    check_positions(s, d, plan)
    rc = 0
    try:
        result = s.run("sch", "drc", "--strict", "--json")
    except RuntimeError as exc:
        rc = exc.args[0][1]
        msg = read(s.log / f"{s.seq:03}-drc.json")
        ctx = msg.get("context", {})
        if not msg.get("ok") or (
            ctx and (ctx.get("projectUuid"), ctx.get("documentUuid")) != (s.project, s.doc)
        ):
            raise
        result = msg["result"]
        if not ctx:
            # CLI 1.19 omits the routing context in normalized DRC responses.
            # Bracket it with two complete subject-checked reads.
            after = s.observe(identity=True)
            check_positions(s, after, plan)
            if d["wires"] != after["wires"]:
                raise ValueError("page changed during DRC")
    if not result.get("strict") or "summary" not in result:
        raise ValueError(result)
    issues = []
    for item in result.get("violations", []):
        for primitive in item.get("raw", {}).get("primitives", []):
            for w in d["wires"]:
                if w["primitiveId"] != primitive["primitiveId"]:
                    continue
                ports = [
                    c["net"]
                    for c in d["components"]
                    if c["componentType"] in ("netport", "netflag")
                    and (c["x"], c["y"]) in [(w["x0"], w["y0"]), (w["x1"], w["y1"])]
                ]
                issues.append({"rule": item["rule"], "ports": ports, "wire": w})
    report = {
        "project": s.project,
        "page": s.doc,
        "source": s.log.relative_to(s.root).as_posix(),
        "returnCode": rc,
        "passed": rc == 0
        and result["passed"]
        and not any(result["summary"][k] for k in ["warn", "fatal", "error"]),
        "result": result,
        "locations": issues,
    }
    dump(s.log / "strict.json", report)
    dump(s.root / "output/strict-drc.json", report)
    print(root.name, rc, report["passed"], result["summary"])
    return report["passed"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("projects", nargs="+", type=Path)
    results = []
    for p in parser.parse_args().projects:
        for r in [p] if (p / "design.json").exists() else pages_for(p.resolve()):
            results.append(strict(r))
    raise SystemExit(0 if all(results) else 1)
