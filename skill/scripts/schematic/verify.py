"""Reacquire native evidence. The verifier never writes design content."""

import hashlib

from audit import box, intersects, review, scene
from execute import check_positions, save_reload
from live import dump, read


def verify(s, plan, details=False):
    out = s.root / "output"
    d = s.observe(identity=True)
    parts = check_positions(s, d, plan)
    for c in s.ir["components"]:
        if parts[c["ref"]]["device"]["uuid"] != c["device"]["deviceUuid"]:
            raise ValueError("device identity " + c["ref"])
    texts = s.run("call", "schematic.visible_text.bboxes")
    report = review(s.spec, plan, d, texts)
    if "board" in s.spec:
        from visual import evaluate

        report["visual"] = evaluate(s.spec, read(s.root / "intent.json"), plan, d)
        report["errors"].extend(report["visual"]["errors"])
    groups = scene(d)
    dump(s.log / "islands.json", groups)
    for key in ("check", "bridge-check", "drc"):
        r = s.run("sch", key, "--json")
        report[key] = {"passed": r["passed"], "summary": r["summary"]}
        if r["passed"] is not True:
            report["errors"].append([key, r.get("findings", r.get("violations"))])
    if (out / "frames.json").exists() and s.run("sch", "frame", "check", "--from", out / "frames.json").get(
        "verified"
    ) is not True:
        report["errors"].append(["frame-check"])
    t = s.run("sch", "titleblock-get")
    if (s.root / "title.json").exists():
        for key, field in read(s.root / "title.json")["fields"].items():
            if t["titleBlockData"].get(key, {}).get("value") != field["value"]:
                report["errors"].append(["title", key])
    prim = d["pagePrimitives"]
    for z, f in plan["frames"].items():
        x, y, X, Y = f["rect"]
        if not any(
            (a["TopLeftX"], a["TopLeftY"], a["Width"], a["Height"]) == (x, Y, X - x, Y - y)
            for a in prim["rectangles"]
        ):
            report["errors"].append(["frame", z])
        if not any(a["Content"] == f["title"] and x < a["X"] < X and y < a["Y"] < Y for a in prim["texts"]):
            report["errors"].append(["caption", z])
    netfile = s.run("sch", "netlist")["artifactPath"]
    raw = read(netfile)
    if raw.get("projectId") != s.project:
        raise ValueError("netlist project")
    netpins = [
        (c["props"]["Designator"] + "." + pin["number"], (pin["name"], pin["net"]))
        for c in raw["components"].values()
        for pin in c["pinInfoMap"].values()
    ]
    from unit_view import physical

    direct = {
        physical(s.spec, ref) + "." + p["pinNumber"]: (p["pinName"], p["net"])
        for ref, c in parts.items()
        for p in c["pins"]
    }
    if "board" in s.spec:
        from board import verify_board

        report["board"] = verify_board(s, d, raw)
        report["errors"].extend(report["board"]["errors"])
        netpins = [(key, value) for key, value in netpins if key in direct]
    if len(netpins) != len(direct) or dict(netpins) != direct:
        report["errors"].append(["manufacturing-netlist-difference"])
    report["netlistPins"] = len(netpins)
    dump(out / "netlist.enet", raw)
    images = {}

    def capture(key, ids=None):
        file = out / (key + ".png")
        args = ["sch", "export-image", "--format", "png", "--out", file]
        if ids:
            args += ["--ids", ",".join(sorted(set(ids)))]
        r = s.run(*args)
        if ids and (r["scope"] != "selection" or r["selectedCount"] < 1):
            raise ValueError(r)
        from identity import native_images

        contents = native_images(file)
        if len(contents) > 1:
            file.replace(file.with_suffix(".zip"))
            for index, blob in enumerate(contents.values()):
                target = file if index == 0 else file.with_name(key + f"-{index}.png")
                target.write_bytes(blob)
                images[target.name] = hashlib.sha256(blob).hexdigest()
        else:
            blob = next(iter(contents.values()))
            if file.read_bytes() != blob:
                file.replace(file.with_suffix(".zip"))
                file.write_bytes(blob)
            images[file.name] = hashlib.sha256(blob).hexdigest()

    capture("schematic")
    if details:
        # EasyEDA 4.1.128 accumulates prior selections even when IDs are explicit.
        for z, f in plan["frames"].items():
            d = save_reload(s)
            check_positions(s, d, plan)
            prim = d["pagePrimitives"]
            b = f["rect"]
            ids = [
                c["primitiveId"]
                for c in d["components"]
                if c["componentType"] != "sheet" and intersects(box(c["bbox"]), b)
            ]
            ids += [
                w["primitiveId"] for w in d["wires"] if intersects((w["x0"], w["y0"], w["x0"], w["y0"]), b)
            ]
            ids += [t["primitiveId"] for t in prim["texts"] if t["Content"] == f["title"]]
            capture(z, ids)
        fresh = save_reload(s)
        check_positions(s, fresh, plan)
        if review(s.spec, plan, fresh, s.run("call", "schematic.visible_text.bboxes"))["errors"]:
            raise ValueError("Changed on reopen")
        capture("schematic")
    report.update(
        images=images,
        source=s.log.relative_to(s.root).as_posix(),
        project=s.project,
        page=s.doc,
        parts=len(parts),
        targetSha256=hashlib.sha256((s.root / "design.json").read_bytes()).hexdigest(),
        measuredText=texts["count"],
        unmeasured=texts.get("unmeasured", []),
    )
    dump(s.log / "report.json", report)
    if not details and (out / "verify.json").exists():
        previous = read(out / "verify.json")
        if previous.get("images", {}).get("schematic.png") == images["schematic.png"]:
            for name, digest in previous["images"].items():
                if (out / name).exists() and hashlib.sha256(
                    (out / name).read_bytes()
                ).hexdigest() == digest:
                    images[name] = digest
    dump(out / "verify.json", report)
    print("parts", len(parts), "signals", len(report["labels"]), "errors", report["errors"][:4], flush=True)
    if report["errors"]:
        raise ValueError("verification failed")
    return report
