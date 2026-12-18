"""Live EasyEDA library lookup and staging-page measurement for arbitrary parts."""

import json
import re
import subprocess
import sys
from collections import defaultdict
from math import ceil
from pathlib import Path

from catalogue import load, number_key, snapshot
from geometry import rectangle, shape
from layout import box, intersects
from live import dump, find_easyeda, read
from orthogonal import tick


def _parse_json_stdout(stdout, cmd_label):
    text = stdout.lstrip("\ufeff \t\r\n")
    if text.startswith("{"):
        return json.loads(text)
    idx = text.find("{")
    if idx >= 0:
        obj, _ = json.JSONDecoder().raw_decode(text[idx:])
        return obj
    raise ValueError(f"easyeda {cmd_label} 未返回有效 JSON: {stdout[:200]}")


def run_cli(*args, project=None, doc=None, window=None, timeout=90, raw=False):
    """Run the easyeda CLI cleanly with UTF-8 output and fail-closed checks."""
    cmd = [find_easyeda(), *map(str, args)]
    if project:
        cmd += ["--project", project]
    if doc:
        cmd += ["--doc", doc]
    if window:
        cmd += ["--window", window]
    run_kwargs = dict(capture_output=True, check=False, timeout=timeout)
    if sys.platform == "win32" and getattr(subprocess.run, "__module__", "") == "subprocess":
        run_kwargs["creationflags"] = 0x08000000
    proc = subprocess.run(cmd, **run_kwargs)
    stdout = proc.stdout.decode("utf-8-sig", "replace")
    stderr = proc.stderr.decode("utf-8", "replace")
    if proc.returncode:
        detail = "\n".join(x for x in (stdout[-600:].strip(), stderr[-400:].strip()) if x)
        raise RuntimeError(f"easyeda {' '.join(args[:3])} 失败 (code={proc.returncode}): {detail}")
    if raw:
        return stdout
    data = _parse_json_stdout(stdout, " ".join(args[:3]))
    if data.get("ok") is False:
        raise RuntimeError(f"easyeda {' '.join(args[:3])} 返回错误: {data.get('error') or data}")
    return data


def _extract_value(dev, item):
    props = (dev.get("property") or {}).get("otherProperty") or {}
    val = str(props.get("Value") or item.get("value") or "").strip()
    if val:
        return val
    # Fall back to standard R/C/L prefix in LCSC Part Name when Value is blank.
    part_name = str(props.get("LCSC Part Name") or "").strip()
    m = re.match(r"^([0-9]+(?:\.[0-9]+)?\s*[kKMmμµunp]?[ΩFHL])(?=$|[\s(（])", part_name)
    return m.group(1).replace(" ", "") if m else ""


def _infer_kind(model, footprint, classification, pins):
    if len(pins) != 2:
        return "IC"
    cls_text = " ".join(classification or []).upper()
    foot = (footprint or "").upper()
    mod = (model or "").upper()
    if "电阻" in cls_text or foot.startswith(("RES-", "R0", "R1")):
        return "R"
    if "电容" in cls_text or foot.startswith(("CAP-", "C0", "C1")):
        return "C"
    if "电感" in cls_text or "磁珠" in cls_text or foot.startswith(("IND-", "L0", "L1")):
        return "L"
    if "晶振" in cls_text or "谐振器" in cls_text or "CRYSTAL" in cls_text or foot.startswith(("HC-49", "XTAL", "OSC")):
        return "Y"
    if "二极管" in cls_text or "LED" in cls_text or foot.startswith(("LED", "DIO-", "DO-", "SOD", "SMA", "SMB")):
        return "D"
    if mod.startswith(("LED", "1N", "SS", "BAT", "ESD", "TVS")):
        return "D"
    return "IC"


def resolve_devices(codes, *, project=None, window=None):
    """Resolve LCSC codes (or unique MPN queries) into live catalogue device records."""
    lcsc_codes = [c for c in codes if re.fullmatch(r"C\d+", c)]
    resolved = {}
    for start in range(0, len(lcsc_codes), 15):
        batch = lcsc_codes[start : start + 15]
        res = run_cli("lib", "by-lcsc", "--lcsc", ",".join(batch), project=project, window=window)["result"]
        by_code = {item["lcsc"]: item for item in res.get("components", []) if item.get("lcsc")}
        for code in batch:
            if code in by_code:
                resolved[code] = by_code[code]
    for code in codes:
        if code in resolved:
            continue
        res = run_cli("lib", "search", "--query", code, "--limit", "10", project=project, window=window)["result"]
        items = res.get("components", [])
        exact = [
            it
            for it in items
            if code in (it.get("lcsc"), it.get("manufacturerId"), it.get("name"))
        ]
        if len(exact) == 1:
            resolved[code] = exact[0]
            continue
        if len(items) == 1:
            resolved[code] = items[0]
            continue
        choices = [f"{it.get('lcsc')}:{it.get('manufacturerId')}:{it.get('footprintName')}" for it in items[:5]]
        raise ValueError(f"器件 {code} 无法在库中唯一解析，请传入准确 LCSC 料号。候选: {choices}")
    records = {}
    for code, item in resolved.items():
        dev = run_cli(
            "lib",
            "device",
            "get",
            "--uuid",
            item["uuid"],
            "--library",
            item["libraryUuid"],
            project=project,
            window=window,
        )["result"]["device"]
        assoc = dev.get("association") or {}
        props = (dev.get("property") or {}).get("otherProperty") or {}
        records[code] = dict(
            code=code,
            catalogueDeviceUuid=item["uuid"],
            libraryUuid=item["libraryUuid"],
            symbolUuid=assoc.get("symbolUuid") or (assoc.get("symbol") or {}).get("uuid") or "",
            footprintUuid=assoc.get("footprintUuid") or (assoc.get("footprint") or {}).get("uuid") or "",
            footprint=item.get("footprintName") or props.get("Supplier Footprint") or "",
            model=str(dev.get("manufacturerId") or item.get("manufacturerId") or dev.get("name") or code),
            supplier=item.get("lcsc") or props.get("Supplier Part") or None,
            nativeValue=str(props.get("Value") or ""),
            value=_extract_value(dev, item),
            subPartNames=list(dev.get("subPartNames") or []),
            classification=list(dev.get("classification") or []),
            description=str(dev.get("description") or ""),
        )
    return records


def _staging_grid(count, bounds, avoid):
    x0, y0, x1, y1 = bounds
    cols = max(1, min(4, count))
    cell_w = max(220, int((x1 - x0 - 80) // max(1, cols)))
    cell_h = 180
    pts = []
    y = tick(y1 - 120)
    while y > y0 + 80 and len(pts) < count:
        for col in range(cols):
            x = tick(x0 + 130 + col * cell_w)
            rect = (x - 95, y - 95, x + 95, y + 95)
            if x + 95 <= x1 - 20 and not any(intersects(rect, k, 5) for k in avoid):
                pts.append((x, y))
                if len(pts) == count:
                    break
        y -= cell_h
    if len(pts) < count:
        raise ValueError(f"暂存页空间不足，需测量 {count} 个符号但只找到 {len(pts)} 个安全槽位")
    return pts


def measure_parts(workspace, codes=None, *, project, doc, window=None, refresh=False):
    """Measure missing (or requested) parts on a blank EasyEDA staging page and save to parts.json."""
    root = Path(workspace).resolve()
    existing_global = load(root)
    local_file = root / "parts.json"
    local_parts = read(local_file)["parts"] if local_file.is_file() else {}
    if not codes:
        circ_path = root / "circuit.json"
        if not circ_path.is_file():
            raise FileNotFoundError(f"未传入 --parts 且缺少 {circ_path}")
        circ = read(circ_path)
        codes = list(dict.fromkeys(row[0] for row in circ.get("parts", {}).values()))
    todo = [c for c in codes if refresh or c not in existing_global]
    if not todo:
        return dict(status="up_to_date", measured=[], total=len(local_parts))

    run_cli("doc", "open", doc, project=project, window=window, raw=True)
    snap = run_cli(
        "sch",
        "list",
        "--include-pins",
        "--include-bbox",
        "--include-wires",
        "--include-page-primitives",
        project=project,
        doc=doc,
        window=window,
    )["result"]
    if snap.get("wires") or any(c["componentType"] != "sheet" for c in snap.get("components", [])):
        raise ValueError(f"测量页 {doc} 不是空白页（已有器件或导线），拒绝自动清理")

    geo = run_cli("sch", "sheet-geometry", "--json", project=project, doc=doc, window=window)["result"]
    bounds = box(geo["sheet"]["bbox"])
    avoid = [box(k["bbox"]) for k in geo.get("keepouts", []) if k.get("hard")]

    metas = resolve_devices(todo, project=project, window=window)
    multipart = [c for c, m in metas.items() if len(m["subPartNames"]) > 1]
    if multipart:
        raise ValueError(f"多单元分部件 {multipart} 需要通过 MCP sch_place_parts 测量，请启动 jlcmcp 网关后再测")

    added = {}
    try:
        for batch_start in range(0, len(todo), 8):
            batch = todo[batch_start : batch_start + 8]
            slots = _staging_grid(len(batch), bounds, avoid)
            ref_to_code = {}
            for idx, (code, (x, y)) in enumerate(zip(batch, slots), 1):
                meta = metas[code]
                tmp_ref = f"M{idx}"
                ref_to_code[tmp_ref] = code
                run_cli(
                    "sch",
                    "place",
                    "--lib",
                    meta["libraryUuid"],
                    "--uuid",
                    meta["catalogueDeviceUuid"],
                    "--designator",
                    tmp_ref,
                    "--x",
                    str(x),
                    "--y",
                    str(y),
                    project=project,
                    doc=doc,
                    window=window,
                )
            measured = run_cli(
                "sch",
                "list",
                "--include-pins",
                "--include-bbox",
                "--include-device-identity",
                "--include-page-primitives",
                project=project,
                doc=doc,
                window=window,
            )["result"]
            metrics = run_cli("call", "schematic.visible_text.bboxes", project=project, doc=doc, window=window)["result"]
            text_sizes = defaultdict(dict)
            for item in metrics.get("items", []):
                if item.get("componentType") == "part" and item.get("key") in ("Name", "Designator"):
                    b = box(item["bbox"])
                    text_sizes[item["designator"]][item["key"]] = [max(10, ceil(b[2] - b[0])), max(8, ceil(b[3] - b[1]))]
            by_ref = {
                c["designator"]: c for c in measured.get("components", []) if c.get("componentType") == "part"
            }
            for tmp_ref, code in ref_to_code.items():
                comp = by_ref[tmp_ref]
                meta = metas[code]
                body, pins_map = shape(comp, 0)
                names = {p["pinNumber"]: p["pinName"] for p in comp["pins"]}
                pins = [
                    dict(
                        pinNumber=n,
                        pinName=names[n],
                        x=round(pins_map[n][0], 6),
                        y=round(pins_map[n][1], 6),
                        rotation=pins_map[n][2],
                    )
                    for n in sorted(pins_map, key=number_key)
                ]
                name_size = text_sizes.get(tmp_ref, {}).get("Name") or [
                    max(12, 6 * len(meta["value"] or meta["model"])),
                    10,
                ]
                unit_entry = dict(
                    unit=comp.get("subPartName") or (meta["subPartNames"][0] if meta["subPartNames"] else f"{meta['model']}.1"),
                    symbolUuid=meta["symbolUuid"],
                    bbox=rectangle(body),
                    pins=pins,
                    nameSize=name_size,
                )
                footprint_name = (comp.get("footprint") or {}).get("name") or meta["footprint"]
                kind = _infer_kind(meta["model"], footprint_name, meta["classification"], pins)
                card = dict(
                    code=code,
                    model=meta["model"],
                    footprint=footprint_name,
                    footprintUuid=meta["footprintUuid"],
                    libraryUuid=meta["libraryUuid"],
                    deviceUuid=meta["catalogueDeviceUuid"],
                    value=meta["value"],
                    nativeValue=meta["nativeValue"],
                    supplier=meta["supplier"],
                    classification=meta["classification"],
                    description=meta["description"],
                    kind=kind,
                    units=[unit_entry],
                    evidence="live-measured",
                    placement="verified",
                )
                added[code] = card
                local_parts[code] = card
            cleared = run_cli("sch", "clear", project=project, doc=doc, window=window)["result"]
            if cleared.get("remaining", 0) != 0:
                raise RuntimeError(f"清理暂存页未完成: {cleared}")
    except Exception:
        # Leave best-effort cleanup of any temporary staging primitives so the page stays clean.
        try:
            run_cli("sch", "clear", project=project, doc=doc, window=window)
        except Exception:
            pass
        raise

    dump(local_file, snapshot(local_parts))
    return dict(
        status="measured",
        measured=sorted(added),
        partsFile=str(local_file),
        total=len(local_parts),
    )
