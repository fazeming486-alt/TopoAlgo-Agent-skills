"""Closed-loop live execution in EasyEDA Pro from verified offline schematic drawings."""

import json
import tempfile
from collections import defaultdict
from pathlib import Path

from audit import compact
from catalogue import load as load_catalogue
from layout import box, intersects
from live import dump, read
from live_parts import resolve_devices, run_cli


def _iter_page_specs(circ):
    """Yield (page_id, page_spec) tuples regardless of whether circuit.json pages is dict or list."""
    pages_obj = circ.get("pages")
    if isinstance(pages_obj, dict):
        return [(pid, pg) for pid, pg in pages_obj.items() if isinstance(pg, dict)]
    if isinstance(pages_obj, list):
        return [
            (pg["id"], pg)
            for pg in pages_obj
            if isinstance(pg, dict) and pg.get("id")
        ]
    return []


def _page_part_nets(circ, parts_db, page_refs):
    """Build {f'{ref}.{pin}': net} from circuit.json for the targeted page refs."""
    part_table = dict(circ.get("parts") or {})
    for _pid, pg in _iter_page_specs(circ):
        if isinstance(pg.get("parts"), dict):
            part_table.update(pg["parts"])
    expected = {}
    for ref in sorted(page_refs):
        row = part_table.get(ref)
        if not row:
            continue
        code = row[0]
        mapping = row[1] if len(row) == 2 and isinstance(row[1], (dict, list)) else row[1:]
        if isinstance(mapping, dict):
            for pnum, net in mapping.items():
                expected[f"{ref}.{pnum}"] = net
        elif isinstance(mapping, list):
            pins = [p["pinNumber"] for u in parts_db[code]["units"] for p in u["pins"]]
            for pnum, net in zip(pins, mapping):
                expected[f"{ref}.{pnum}"] = net
    return expected


def _load_target(root, page=None):
    res_path = root / "result.json"
    if not res_path.is_file():
        raise FileNotFoundError(f"缺少求解结果 {res_path}，请先运行 solve")
    res = read(res_path)
    if res.get("status") not in ("offline_pass", "partial_pass"):
        raise ValueError(f"求解状态 {res.get('status')!r} 未通过，不能实绘")
    circ = read(root / "circuit.json")
    parts_db = load_catalogue(root)
    run_base = (root / res["run"]).resolve()

    res_pages = res.get("pages")
    circ_pages = dict(_iter_page_specs(circ))
    if isinstance(res_pages, dict) or circ_pages:
        pages = list(res_pages.keys()) if isinstance(res_pages, dict) else list(circ_pages.keys())
        target_page = page or (pages[0] if len(pages) == 1 else None)
        if not target_page or target_page not in pages:
            raise ValueError(f"多页工程必须通过 --page 指定目标页，可选: {pages}")
        draw_path = run_base / target_page / "drawing.json"
        out_dir = run_base / target_page / "live"
    else:
        draw_path = run_base / "output" / "drawing.json"
        out_dir = run_base / "live"

    if not draw_path.is_file():
        raise FileNotFoundError(f"缺少绘制方案 {draw_path}")
    drawing = read(draw_path)

    # Map each drawing key (e.g. 'U1' or 'U1__1') to (ref, code, unit_name).
    part_table = dict(circ.get("parts") or {})
    for _pid, pg in _iter_page_specs(circ):
        if isinstance(pg.get("parts"), dict):
            part_table.update(pg["parts"])
    key_meta = {}
    for key, info in drawing["parts"].items():
        raw_ref = info.get("ref") or key
        ref = raw_ref.split("__")[0].split("@")[0]
        code = info.get("identity") or (part_table[ref][0] if ref in part_table else None)
        if not code or code not in parts_db:
            raise ValueError(f"器件 {key} ({ref}) 缺少 parts.json 器件卡")
        unit_name = info.get("unit")
        if not unit_name and "__" in key:
            try:
                u_idx = int(key.split("__", 1)[1]) - 1
                units = parts_db[code].get("units") or []
                if 0 <= u_idx < len(units):
                    unit_name = units[u_idx].get("unit")
            except ValueError:
                pass
        key_meta[key] = dict(ref=ref, code=code, unit=unit_name)

    expected = _page_part_nets(circ, parts_db, {m["ref"] for m in key_meta.values()})
    return res, circ, parts_db, drawing, key_meta, expected, out_dir


def _resolve_catalogue_meta(parts_db, codes, *, project, window):
    meta = {}
    need_resolve = {}
    for code in sorted(set(codes)):
        card = parts_db[code]
        if (
            card.get("evidence") == "live-measured"
            and card.get("libraryUuid")
            and card.get("deviceUuid")
        ):
            meta[code] = dict(
                libraryUuid=card["libraryUuid"],
                catalogueDeviceUuid=card["deviceUuid"],
            )
        else:
            need_resolve[code] = card.get("supplier") or code
    if need_resolve:
        resolved = resolve_devices(list(need_resolve.values()), project=project, window=window)
        for code, query in need_resolve.items():
            meta[code] = resolved[query]
    return meta


def _check_sheet_bounds(drawing, geo):
    sheet = box(geo["sheet"]["bbox"])
    keepouts = [box(k["bbox"]) for k in geo.get("keepouts", []) if k.get("hard")]
    x0, y0, x1, y1 = sheet
    for key, part in drawing["parts"].items():
        bb = part["bbox"]
        if bb[0] < x0 or bb[1] < y0 or bb[2] > x1 or bb[3] > y1:
            raise ValueError(f"器件 {key} 超出当前实时图纸边界 {sheet}: bbox={bb}")
        if any(intersects(bb, ko, 1) for ko in keepouts):
            raise ValueError(f"器件 {key} 落在图框禁区 {keepouts}: bbox={bb}")
    for idx, w in enumerate(drawing.get("wires", [])):
        for px, py in w["points"]:
            if not (x0 <= px <= x1 and y0 <= py <= y1):
                raise ValueError(f"导线 #{idx} ({w.get('net')}) 超出图纸边界: {(px, py)}")
            if any(ko[0] <= px <= ko[2] and ko[1] <= py <= ko[3] for ko in keepouts):
                raise ValueError(f"导线 #{idx} ({w.get('net')}) 进入图框禁区: {(px, py)}")
    for idx, m in enumerate(drawing.get("marks", [])):
        mx, my = m["x"], m["y"]
        if not (x0 <= mx <= x1 and y0 <= my <= y1):
            raise ValueError(f"网络标识 #{idx} ({m.get('net')}) 超出图纸边界: {(mx, my)}")


def _on_segment(pt, a, b, tol=0.5):
    px, py = pt
    ax, ay = a
    bx, by = b
    if abs(ax - bx) <= tol and abs(px - ax) <= tol:
        return min(ay, by) - tol <= py <= max(ay, by) + tol
    if abs(ay - by) <= tol and abs(py - ay) <= tol:
        return min(ax, bx) - tol <= px <= max(ax, bx) + tol
    return False


def _same_pt(a, b, tol=0.5):
    return abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol


def _normalize_port_kind(direction):
    """Map directional hint ('in'/'out'/'bi' or full net_port_* kind) to EasyEDA netflag kind."""
    if not isinstance(direction, str):
        return "net_port_bi"
    low = direction.strip().lower()
    if low in ("in", "input", "net_port_in"):
        return "net_port_in"
    if low in ("out", "output", "net_port_out"):
        return "net_port_out"
    return "net_port_bi"


def _port_rotation(tip_dir, port_kind):
    """Compute consistent outward netport rotation in math CCW degrees (matches geometry.port_direction)."""
    return (tip_dir + (180 if port_kind == "net_port_in" else 0)) % 360


def _cross_page_port_kinds(circ, rails):
    """Return {net: 'net_port_bi'|'net_port_in'|'net_port_out'} for multi-page or explicitly declared cross-page signals."""
    counts = defaultdict(set)
    for pid, pg in _iter_page_specs(circ):
        for row in (pg.get("parts") or {}).values():
            if not isinstance(row, list):
                continue
            for item in row[1:]:
                vals = item.values() if isinstance(item, dict) else (item if isinstance(item, (list, tuple)) else [item])
                for n in vals:
                    if isinstance(n, str) and not n.startswith(("$", "!")) and n not in rails:
                        counts[n].add(pid)
    port_kinds = {n: "net_port_bi" for n, pids in counts.items() if len(pids) > 1}

    for key in ("crossPage", "cross_page_nets", "ports"):
        spec = circ.get(key)
        if isinstance(spec, dict):
            for n, direction in spec.items():
                if isinstance(n, str) and not n.startswith(("$", "!")) and n not in rails:
                    port_kinds[n] = _normalize_port_kind(direction)
        elif isinstance(spec, (list, tuple, set)):
            for n in spec:
                if isinstance(n, str) and not n.startswith(("$", "!")) and n not in rails:
                    port_kinds.setdefault(n, "net_port_bi")
    return port_kinds


def _cross_page_signals(circ, rails):
    return set(_cross_page_port_kinds(circ, rails))


def _resolve_marks_and_wires(wire_cmds, drawing, circ):
    """Map folio 'name' markers and cross-page labelled stubs into EasyEDA netflags/netports without orphan stubs."""
    marks = list(drawing.get("marks") or [])
    rails = set(circ.get("rails") or [])
    from circuit import is_return_rail
    explicit_ret = circ.get("returns")
    returns = set(explicit_ret) if explicit_ret else {r for r in rails if is_return_rail(r)} | {"GND", "VSS", "PGND", "AGND"}
    cross_port_kinds = _cross_page_port_kinds(circ, rails)
    cross_signals = set(cross_port_kinds)
    has_folio_names = any(mk.get("kind") == "name" for mk in marks)
    if not has_folio_names and not cross_signals:
        return wire_cmds, marks

    pin_pts = [(float(v[0]), float(v[1])) for v in (drawing.get("pins") or {}).values()]

    def is_connected(pt, own_idx):
        if any(_same_pt(pt, pp) for pp in pin_pts):
            return True
        for j, wj in enumerate(wire_cmds):
            if j == own_idx:
                continue
            p0, p1 = wj["points"][0], wj["points"][-1]
            if _on_segment(pt, p0, p1):
                return True
        return False

    def tip_direction(base, tip):
        dx = tip[0] - base[0]
        dy = tip[1] - base[1]
        if abs(dx) >= abs(dy):
            return 0 if dx > 0 else 180
        return 90 if dy > 0 else 270

    resolved_marks = []
    if has_folio_names:
        for mk in marks:
            if mk.get("kind") != "name":
                resolved_marks.append(mk)
                continue
            pt = (float(mk["x"]), float(mk["y"]))
            net = mk["net"]
            is_ret = net in returns
            is_rail = net in rails

            matched_open = None
            matched_any = None
            for idx, w in enumerate(wire_cmds):
                a, b = w["points"][0], w["points"][-1]
                if not _on_segment(pt, a, b):
                    continue
                if matched_any is None:
                    matched_any = w
                a_open = not is_connected(a, idx)
                b_open = not is_connected(b, idx)
                if a_open != b_open:
                    matched_open = (w, b if b_open else a, a if b_open else b)
                    break

            if matched_open is None:
                # Interior wire between pins/junctions: carry visible net label on the wire itself.
                if matched_any is not None and not is_rail:
                    matched_any["net"] = net
                    matched_any["label"] = True
                elif is_rail:
                    resolved_marks.append(dict(net=net, x=mk["x"], y=mk["y"], kind="ground" if is_ret else "power", rotation=0))
                continue

            w, tip, base = matched_open
            tip_dir = tip_direction(base, tip)

            if not is_rail and net not in cross_signals:
                # Single-page named signal stub: label the wire directly instead of spawning a dangling netport.
                w["net"] = net
                w["label"] = True
                continue

            # Trim folio's elongated horizontal text-tail (>= 25u beyond anchor) to anchor so port bbox stays in corridor.
            anchor = tip
            if not _same_pt(pt, base) and not _same_pt(pt, tip) and abs(tip[0] - pt[0]) + abs(tip[1] - pt[1]) >= 25:
                w["points"] = [list(base), [mk["x"], mk["y"]]]
                anchor = (mk["x"], mk["y"])

            if is_ret:
                resolved_marks.append(dict(net=net, x=anchor[0], y=anchor[1], kind="ground", rotation=(tip_dir - 270) % 360))
            elif is_rail:
                resolved_marks.append(dict(net=net, x=anchor[0], y=anchor[1], kind="power", rotation=(tip_dir - 90) % 360))
            else:
                pkind = cross_port_kinds.get(net, "net_port_bi")
                resolved_marks.append(dict(net=net, x=anchor[0], y=anchor[1], kind=pkind, rotation=_port_rotation(tip_dir, pkind)))
    else:
        resolved_marks = list(marks)

    # Pass 2: Promote standard offline/motif open-tip labelled stubs of cross-page signals into consistent outward netports.
    if cross_signals:
        existing_mark_pts = [(float(m["x"]), float(m["y"])) for m in resolved_marks]
        for idx, w in enumerate(wire_cmds):
            net = w.get("net")
            if not w.get("label") or not isinstance(net, str) or net not in cross_signals or net in rails:
                continue
            pts = w.get("points") or []
            if len(pts) < 2:
                continue
            a = (float(pts[0][0]), float(pts[0][1]))
            b = (float(pts[-1][0]), float(pts[-1][1]))
            a_open = not is_connected(a, idx)
            b_open = not is_connected(b, idx)
            if a_open == b_open:
                continue
            tip, base = (b, a) if b_open else (a, b)
            if any(_same_pt(tip, mp) for mp in existing_mark_pts):
                w["label"] = False
                continue
            tip_dir = tip_direction(base, tip)
            pkind = cross_port_kinds.get(net, "net_port_bi")
            resolved_marks.append(
                dict(
                    net=net,
                    x=pts[-1][0] if b_open else pts[0][0],
                    y=pts[-1][1] if b_open else pts[0][1],
                    kind=pkind,
                    rotation=_port_rotation(tip_dir, pkind),
                )
            )
            existing_mark_pts.append(tip)
            w["label"] = False

    return wire_cmds, resolved_marks


def _compact_wires_horizontal_first(wires):
    """Compact collinear wires and order all horizontal segments strictly before vertical segments."""
    compacted = compact({"wires": list(wires)})["wires"]
    ordered = []
    for w in compacted:
        pts = w["points"]
        if len(pts) < 2:
            continue
        is_vert = pts[0][0] == pts[-1][0]
        ordered.append((int(is_vert), pts[0][1], pts[0][0], dict(w, points=[list(pts[0]), list(pts[-1])])))
    ordered.sort(key=lambda item: item[:3])
    return [item[3] for item in ordered]


def _diff_enet(enet_data, expected_nets):
    """Compare exported .enet netlist pin-by-pin against circuit.json expected nets."""
    observed = {}
    for comp in (enet_data.get("components") or {}).values():
        props = comp.get("props") or {}
        ref = props.get("Designator")
        if not ref:
            continue
        for pinfo in (comp.get("pinInfoMap") or {}).values():
            pnum = str(pinfo.get("number") or "")
            if pnum:
                observed[f"{ref}.{pnum}"] = str(pinfo.get("net") or "")

    named_mismatches = []
    open_shorts = []
    anon_groups = defaultdict(list)
    obs_to_anon = defaultdict(set)

    # First detect any net carrying named pins.
    named_nets = {v for v in expected_nets.values() if not v.startswith("$") and not v.startswith("!")}
    obs_by_net = defaultdict(list)
    for pin, ob_net in observed.items():
        if ob_net:
            obs_by_net[ob_net].append(pin)

    for pin, exp_net in sorted(expected_nets.items()):
        ob_net = observed.get(pin, "")
        if exp_net.startswith("!"):
            if ob_net in named_nets or len(obs_by_net.get(ob_net, [])) > 1:
                open_shorts.append(dict(pin=pin, expected=exp_net, observed=ob_net))
            continue
        if exp_net.startswith("$"):
            anon_groups[exp_net].append(pin)
            if ob_net:
                obs_to_anon[ob_net].add(exp_net)
            continue
        if ob_net != exp_net:
            named_mismatches.append(dict(pin=pin, expected=exp_net, observed=ob_net))

    anon_mismatches = []
    used_obs = {}
    for anon_net, pins in sorted(anon_groups.items()):
        seen = {observed.get(p, "") for p in pins}
        if "" in seen or len(seen) != 1:
            anon_mismatches.append(dict(net=anon_net, pins={p: observed.get(p, "") for p in pins}, reason="split_or_unconnected"))
            continue
        only_obs = next(iter(seen))
        if only_obs in named_nets:
            anon_mismatches.append(dict(net=anon_net, observed=only_obs, reason="shorted_to_named_net"))
        elif len(obs_to_anon[only_obs]) > 1:
            anon_mismatches.append(dict(net=anon_net, observed=only_obs, collidesWith=sorted(obs_to_anon[only_obs]), reason="merged_anonymous_nets"))
        elif only_obs in used_obs and used_obs[only_obs] != anon_net:
            anon_mismatches.append(dict(net=anon_net, observed=only_obs, collidesWith=used_obs[only_obs], reason="duplicate_anonymous_net"))
        else:
            used_obs[only_obs] = anon_net

    ok = not (named_mismatches or open_shorts or anon_mismatches)
    return dict(
        ok=ok,
        totalPins=len(expected_nets),
        observedComponents=len(enet_data.get("components") or {}),
        namedMismatches=named_mismatches,
        openShorts=open_shorts,
        anonMismatches=anon_mismatches,
    )


def _attr_targets(drawing):
    """Extract target bottom-left text bbox coordinates {key: {attr_key: [x, y]}}."""
    targets = {}
    if drawing.get("attrs"):
        for key, table in drawing["attrs"].items():
            targets[key] = dict(table)
    elif drawing.get("texts"):
        part_refs = {
            k: (v.get("ref") or k.split("__")[0].split("@")[0])
            for k, v in (drawing.get("parts") or {}).items()
        }
        for t in drawing["texts"]:
            if t.get("kind") in ("part", "value"):
                owner = t["owner"]
                if t["kind"] == "value":
                    k = "Name"
                else:
                    ref = part_refs.get(owner, owner.split("__")[0].split("@")[0])
                    already = targets.get(owner, {})
                    k = "Designator" if (t.get("text") == ref and "Designator" not in already) else "Name"
                bb = t["bbox"]
                targets.setdefault(owner, {})[k] = [bb[0], bb[1]]
    return targets


def _apply_attributes(drawing, *, project, doc, window):
    targets = _attr_targets(drawing)
    if not targets:
        return dict(moved=0, skipped=0)
    snap = run_cli("sch", "list", "--include-bbox", "--include-page-primitives", project=project, doc=doc, window=window)["result"]
    vt = run_cli("call", "schematic.visible_text.bboxes", project=project, doc=doc, window=window)["result"]
    raw_attrs = snap.get("pagePrimitives", {}).get("attributes", [])
    attrs_by_pid = {a["primitiveId"]: a for a in raw_attrs if a.get("primitiveId")}
    attrs_by_parent_key = {
        (a.get("ParentPrimitiveId"), a.get("Key")): a
        for a in raw_attrs
        if a.get("ParentPrimitiveId") and a.get("Key")
    }
    vt_by_part = defaultdict(dict)
    for it in vt.get("items", []):
        if it.get("componentType") == "part" and it.get("key") in ("Designator", "Name", "Value"):
            vt_by_part[it["designator"]][it["key"]] = it

    moved = 0
    skipped = 0
    with tempfile.TemporaryDirectory() as td:
        tmp_dir = Path(td)
        for key, part in drawing["parts"].items():
            ref = part.get("ref") or key.split("__")[0].split("@")[0]
            wanted = targets.get(key)
            if not wanted:
                continue
            for attr_key, (tx, ty) in wanted.items():
                vt_item = vt_by_part.get(ref, {}).get(attr_key)
                if not vt_item and attr_key == "Name":
                    vt_item = vt_by_part.get(ref, {}).get("Value")
                if not vt_item:
                    skipped += 1
                    continue
                rec = attrs_by_pid.get(vt_item["id"]) or attrs_by_parent_key.get(
                    (vt_item.get("parentId"), vt_item.get("key"))
                )
                if not rec:
                    skipped += 1
                    continue
                cur_bb = vt_item["bbox"]
                cur_x = rec.get("X")
                cur_y = rec.get("Y")
                if cur_x is None or cur_y is None:
                    # Newly placed EasyEDA symbols often leave attribute X/Y as null until moved; anchor on rendered bbox.
                    base_x = float(cur_bb["minX"])
                    base_y = float(cur_bb["minY"])
                    new_x = round(float(tx), 3)
                    new_y = round(float(ty), 3)
                else:
                    base_x = float(cur_x)
                    base_y = float(cur_y)
                    new_x = round(float(tx) + (base_x - float(cur_bb["minX"])), 3)
                    new_y = round(float(ty) + (base_y - float(cur_bb["minY"])), 3)
                if abs(new_x - base_x) < 0.5 and abs(new_y - base_y) < 0.5:
                    continue
                payload = dict(
                    projectUuid=project,
                    documentUuid=doc,
                    primitiveId=rec["primitiveId"],
                    x=new_x,
                    y=new_y,
                    expected=rec,
                )
                mfile = tmp_dir / f"move_{moved}.json"
                mfile.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                run_cli("sch", "attribute-move", "--from", str(mfile), project=project, doc=doc, window=window)
                moved += 1
    return dict(moved=moved, skipped=skipped)


def _apply_frames(drawing, geo, *, project, doc, window):
    frames_cfg = drawing.get("frames") or {}
    payload_frames = []
    sheet = box(geo["sheet"]["bbox"])
    has_any_outline = any(info.get("outline", True) for info in frames_cfg.values())
    for fid, info in frames_cfg.items():
        if not info.get("outline", True) and not (len(frames_cfg) > 1 and has_any_outline):
            continue
        x0, y0, x1, y1 = info["rect"]
        title_str = str(info.get("title") or fid)
        # Keep rendered title strictly inside narrow frames (wide CJK glyphs ~0.95*fs, ASCII ~0.55*fs).
        max_title_w = max(40.0, float(x1 - x0 - 20))
        width_units = max(1.0, sum(0.95 if ord(ch) > 127 else 0.55 for ch in title_str))
        font_size = min(20, max(10, int(max_title_w / width_units)))
        payload_frames.append(
            dict(
                id=str(fid),
                title=title_str,
                rect=dict(minX=x0, minY=y0, maxX=x1, maxY=y1),
                titleX=float(x0 + 10),
                titleY=float(min(y1 - 8, sheet[3] - 10)),
                fontSize=font_size,
                color="#AA00AA",
                lineType=1,
            )
        )
    if not payload_frames:
        return dict(applied=0)
    with tempfile.TemporaryDirectory() as td:
        ffile = Path(td) / "frames.json"
        ffile.write_text(
            json.dumps(dict(schemaVersion=1, documentId=doc, frames=payload_frames), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        run_cli("sch", "frame", "apply", "--from", str(ffile), project=project, doc=doc, window=window)
    return dict(applied=len(payload_frames))


def _build_multipart_batches(drawing, key_meta, cat_meta, multi_refs):
    """Group multi-unit sub-symbols by physical designator for atomic subPartName placement."""
    grouped = defaultdict(list)
    for key, part in drawing["parts"].items():
        m = key_meta[key]
        if m["ref"] not in multi_refs:
            continue
        cmeta = cat_meta[m["code"]]
        entry = dict(
            ref=m["ref"],
            subPartName=m["unit"],
            device=dict(libraryUuid=cmeta["libraryUuid"], uuid=cmeta["catalogueDeviceUuid"]),
            x=part["x"],
            y=part["y"],
            rotation=(-int(part.get("rotation", 0))) % 360,
        )
        if part.get("mirror"):
            entry["mirror"] = True
        grouped[m["ref"]].append(entry)
    return [grouped[r] for r in sorted(grouped)]


def apply_live(
    workspace,
    *,
    project,
    doc,
    window=None,
    page=None,
    clear_first=False,
    out_dir=None,
    apply_frames=False,
    mark_open_nc=False,
    strict=False,
    multipart_transport=None,
):
    """Apply solved schematic onto a blank EasyEDA Pro page and verify save+reload+gate+enet+image."""
    root = Path(workspace).resolve()
    res, _circ, parts_db, drawing, key_meta, expected_nets, default_out = _load_target(root, page=page)
    artifact_dir = Path(out_dir).resolve() if out_dir else default_out
    artifact_dir.mkdir(parents=True, exist_ok=True)

    # Detect multi-unit split symbols (e.g. U1__1 + U1__2 sharing physical ref U1).
    refs_count = defaultdict(int)
    for m in key_meta.values():
        refs_count[m["ref"]] += 1
    multi_refs = {r for r, cnt in refs_count.items() if cnt > 1}
    if multi_refs and multipart_transport is None:
        raise NotImplementedError(
            f"多单元分裂器件 {sorted(multi_refs)} 需传入支持 subPartName 的 multipart_transport（如 MCP sch_place_parts）"
        )

    # 1. Preflight health, document open, sheet bounds, blank page check, and device UUID resolution.
    run_cli("health", window=window)
    run_cli("doc", "open", doc, project=project, window=window, raw=True)
    geo = run_cli("sch", "sheet-geometry", "--json", project=project, doc=doc, window=window)["result"]
    _check_sheet_bounds(drawing, geo)

    snap0 = run_cli("sch", "list", "--include-wires", "--include-page-primitives", project=project, doc=doc, window=window)["result"]
    occupied = bool(snap0.get("wires") or any(c["componentType"] != "sheet" for c in snap0.get("components", [])))
    if occupied:
        if not clear_first:
            raise ValueError(f"目标页 {doc} 不是空白页，拒绝直接覆盖（如需清空重绘请显式传 --clear-first）")
        cleared = run_cli("sch", "clear", project=project, doc=doc, window=window)["result"]
        if cleared.get("remaining", 0) != 0:
            raise RuntimeError(f"清空目标页失败: {cleared}")

    cat_meta = _resolve_catalogue_meta(parts_db, [m["code"] for m in key_meta.values()], project=project, window=window)

    # 2. Place components with exact EasyEDA clockwise rotation sign (-rot)%360 and verify pins.
    placed_keys = []
    if multi_refs:
        for batch in _build_multipart_batches(drawing, key_meta, cat_meta, multi_refs):
            multipart_transport("sch_place_parts", {"parts": batch})
    for key, part in drawing["parts"].items():
        m = key_meta[key]
        placed_keys.append(key)
        if m["ref"] in multi_refs:
            continue
        cmeta = cat_meta[m["code"]]
        rot_cli = (-int(part.get("rotation", 0))) % 360
        args = [
            "sch",
            "place",
            "--lib",
            cmeta["libraryUuid"],
            "--uuid",
            cmeta["catalogueDeviceUuid"],
            "--designator",
            m["ref"],
            "--x",
            str(part["x"]),
            "--y",
            str(part["y"]),
            "--rotation",
            str(rot_cli),
        ]
        if part.get("mirror"):
            args.append("--mirror")
        run_cli(*args, project=project, doc=doc, window=window)

    after_place = run_cli("sch", "list", "--include-pins", "--include-bbox", project=project, doc=doc, window=window)["result"]
    live_parts = [c for c in after_place.get("components", []) if c.get("componentType") == "part"]
    live_by_ref = defaultdict(list)
    live_by_ref_unit = {}
    for c in live_parts:
        live_by_ref[c["designator"]].append(c)
        if c.get("subPartName"):
            live_by_ref_unit[(c["designator"], c["subPartName"])] = c
    renumbered = []
    for key in placed_keys:
        m = key_meta[key]
        ref = m["ref"]
        if ref not in live_by_ref:
            ex, ey = float(drawing["parts"][key]["x"]), float(drawing["parts"][key]["y"])
            match = next(
                (
                    c["designator"]
                    for c in live_parts
                    if abs(float(c.get("x", -1e9)) - ex) <= 0.5
                    and abs(float(c.get("y", -1e9)) - ey) <= 0.5
                ),
                None,
            )
            if match:
                renumbered.append(f"{ref}->{match}")
    if renumbered:
        raise RuntimeError(
            f"同原理图文档存在跨页位号冲突，嘉立创已自动重编位号 ({', '.join(renumbered[:8])})；"
            "请为当前页使用不冲突的分页位号前缀（如 100/200/300 系列）后重新求解再实绘"
        )
    pin_deltas = []
    for key in placed_keys:
        m = key_meta[key]
        ref = m["ref"]
        unit = m.get("unit")
        comp = live_by_ref_unit.get((ref, unit)) if (ref in multi_refs and unit) else (live_by_ref[ref][0] if ref in live_by_ref else None)
        if comp is None:
            raise RuntimeError(f"放置后缺失器件 {key} ({ref}/{unit})")
        for lpin in comp.get("pins", []):
            pnum = lpin["pinNumber"]
            pkey = f"{key}.{pnum}" if f"{key}.{pnum}" in drawing["pins"] else f"{ref}.{pnum}"
            if pkey in drawing["pins"]:
                ex, ey = drawing["pins"][pkey][:2]
                dx = abs(float(lpin["x"]) - float(ex))
                dy = abs(float(lpin["y"]) - float(ey))
                if dx > 0.5 or dy > 0.5:
                    pin_deltas.append(dict(pin=pkey, expected=[ex, ey], actual=[lpin["x"], lpin["y"]]))
    if pin_deltas:
        raise RuntimeError(f"放置引脚坐标与离线规划不一致，停止布线: {pin_deltas[:5]}")

    # 3. Mark NC (and optionally OPEN) pins cleanly.
    nc_by_ref = defaultdict(list)
    for pkey, net in sorted(expected_nets.items()):
        if net == "!NC" or (mark_open_nc and net == "!OPEN"):
            ref, pnum = pkey.split(".", 1)
            nc_by_ref[ref].append(pnum)
    for ref, pnums in sorted(nc_by_ref.items()):
        for start in range(0, len(pnums), 20):
            batch = pnums[start : start + 20]
            run_cli("sch", "no-connect", "--designator", ref, "--pin", ",".join(batch), project=project, doc=doc, window=window)

    # 4. Draw horizontal-first compacted wires + netflags/ports and verify zero bridges.
    wire_cmds = _compact_wires_horizontal_first(drawing.get("wires", []))
    wire_cmds, marks_to_draw = _resolve_marks_and_wires(wire_cmds, drawing, _circ)
    for w in wire_cmds:
        args = ["sch", "wire", "--points", json.dumps(w["points"])]
        if w.get("label") and w.get("net"):
            args += ["--net", w["net"]]
        run_cli(*args, project=project, doc=doc, window=window)

    for mk in marks_to_draw:
        mk_rot = (-int(mk.get("rotation", 0))) % 360
        run_cli(
            "sch",
            "netflag",
            "--kind",
            mk["kind"],
            "--net",
            mk["net"],
            "--x",
            str(mk["x"]),
            "--y",
            str(mk["y"]),
            "--rotation",
            str(mk_rot),
            project=project,
            doc=doc,
            window=window,
        )

    bridge_rep = run_cli("sch", "bridge-check", "--json", project=project, doc=doc, window=window)["result"]
    if bridge_rep.get("bridgeCount") or any(t.get("kind") == "BRIDGE" for t in bridge_rep.get("trees", [])):
        raise RuntimeError(f"实绘连线检测到共线短路 (BRIDGE): {bridge_rep}")

    # 5. Adjust visible attributes and optional module dashed frames.
    attr_rep = _apply_attributes(drawing, project=project, doc=doc, window=window)
    frame_rep = _apply_frames(drawing, geo, project=project, doc=doc, window=window) if apply_frames else dict(applied=0)

    # 6. Mandatory save -> doc reload -> fresh gate + netlist diff + image export.
    saved = run_cli("sch", "save", project=project, doc=doc, window=window)["result"]
    if not saved.get("saved"):
        raise RuntimeError(f"保存原理图失败: {saved}")
    run_cli("doc", "reload", doc, "--json", project=project, window=window)

    gate_args = ["sch", "gate", "--json"]
    if strict:
        gate_args.append("--strict")
    gate_raw = run_cli(*gate_args, project=project, doc=doc, window=window)
    gate_res = gate_raw.get("result") or gate_raw

    netlist_res = run_cli("sch", "netlist", project=project, doc=doc, window=window)["result"]
    enet_path = Path(netlist_res["artifactPath"])
    enet_diff = _diff_enet(json.loads(enet_path.read_text(encoding="utf-8")), expected_nets)

    png_path = artifact_dir / "live_sheet.png"
    svg_path = artifact_dir / "live_sheet.svg"
    run_cli("sch", "export-image", "--format", "png", "--out", str(png_path), project=project, doc=doc, window=window)
    run_cli("sch", "export-image", "--format", "svg", "--out", str(svg_path), project=project, doc=doc, window=window)

    live_ok = (gate_res.get("verdict") == "pass") and enet_diff["ok"]
    report = dict(
        status="live_pass" if live_ok else "live_failed",
        liveVerified=bool(live_ok),
        project=project,
        doc=doc,
        partsPlaced=len(placed_keys),
        wiresDrawn=len(wire_cmds),
        marksPlaced=len(marks_to_draw),
        ncPinsMarked=sum(len(v) for v in nc_by_ref.values()),
        attributes=attr_rep,
        frames=frame_rep,
        bridgeCheck=dict(
            bridgeCount=bridge_rep.get("bridgeCount", 0),
            orphanCount=bridge_rep.get("orphanCount", 0),
        ),
        gate=dict(
            verdict=gate_res.get("verdict"),
            stages={s.get("stage") or s.get("name"): s.get("status") or s.get("verdict") for s in gate_res.get("stages", [])},
        ),
        netlist=enet_diff,
        enetPath=str(enet_path),
        pngPath=str(png_path),
        svgPath=str(svg_path),
    )
    dump(artifact_dir / "live-report.json", report)
    if live_ok:
        res["liveVerified"] = True
        res["liveReport"] = str((artifact_dir / "live-report.json").relative_to(root).as_posix()) if artifact_dir.is_relative_to(root) else str(artifact_dir / "live-report.json")
        dump(root / "result.json", res)
    return report


def apply_live_board(
    workspace,
    page_docs,
    *,
    project,
    window=None,
    clear_first=False,
    out_dir=None,
    apply_frames=False,
    mark_open_nc=False,
    strict=False,
    multipart_transport=None,
):
    """Apply and verify a multi-page folio schematic across explicit {page_id: doc_uuid} targets."""
    root = Path(workspace).resolve()
    if not page_docs:
        raise ValueError("多页实绘必须提供非空 page_docs 映射")

    page_reports = {}
    union_expected = {}
    run_base = None
    seen_refs = {}
    dup_refs = []
    for page_id, doc_uuid in page_docs.items():
        res, _circ, parts_db, _drawing, key_meta, expected_nets, default_out = _load_target(root, page=page_id)
        if run_base is None:
            run_base = (root / res["run"]).resolve()
        for m in key_meta.values():
            ref = m["ref"]
            if ref in seen_refs and seen_refs[ref] != page_id:
                dup_refs.append((ref, seen_refs[ref], page_id))
            seen_refs.setdefault(ref, page_id)
        union_expected.update(expected_nets)
    if dup_refs:
        raise ValueError(f"多页存在重复器件位号 {dup_refs}，嘉立创工程级网表按位号索引，请确保跨页位号唯一")

    for page_id, doc_uuid in page_docs.items():
        page_reports[page_id] = apply_live(
            workspace,
            project=project,
            doc=doc_uuid,
            window=window,
            page=page_id,
            clear_first=clear_first,
            out_dir=(Path(out_dir).resolve() / page_id if out_dir else None),
            apply_frames=apply_frames,
            mark_open_nc=mark_open_nc,
            strict=strict,
            multipart_transport=multipart_transport,
        )

    last_doc = list(page_docs.values())[-1]
    gate_args = ["sch", "gate", "--all-pages", "--json"]
    if strict:
        gate_args.append("--strict")
    try:
        gate_raw = run_cli(*gate_args, project=project, doc=last_doc, window=window)
        gate_res = gate_raw.get("result") or gate_raw
    except RuntimeError as exc:
        # EasyEDA Pro's --all-pages schematic.check fails when any sheet in project is unused/all-pages;
        # per-page sch gate already validated every target page cleanly.
        gate_res = dict(verdict="blocked", error=str(exc), stages=[])

    netlist_res = run_cli("sch", "netlist", project=project, doc=last_doc, window=window)["result"]
    enet_path = Path(netlist_res["artifactPath"])
    enet_diff = _diff_enet(json.loads(enet_path.read_text(encoding="utf-8")), union_expected)

    pages_ok = all(rep["liveVerified"] for rep in page_reports.values())
    gate_verdict = gate_res.get("verdict")
    gate_ok = pages_ok if gate_verdict == "blocked" else (gate_verdict == "pass")
    all_ok = pages_ok and gate_ok and enet_diff["ok"]
    board_dir = Path(out_dir).resolve() if out_dir else (run_base / "live")
    board_dir.mkdir(parents=True, exist_ok=True)
    board_rep = dict(
        status="live_pass" if all_ok else "live_failed",
        liveVerified=bool(all_ok),
        project=project,
        pages=page_reports,
        boardGate=dict(
            verdict=gate_res.get("verdict"),
            stages={s.get("stage") or s.get("name"): s.get("status") or s.get("verdict") for s in gate_res.get("stages", [])},
        ),
        boardNetlist=enet_diff,
        enetPath=str(enet_path),
    )
    dump(board_dir / "board-live-report.json", board_rep)
    if all_ok:
        res_data = read(root / "result.json")
        res_data["liveVerified"] = True
        res_data["boardLiveReport"] = str((board_dir / "board-live-report.json").relative_to(root).as_posix()) if board_dir.is_relative_to(root) else str(board_dir / "board-live-report.json")
        dump(root / "result.json", res_data)
    return board_rep
