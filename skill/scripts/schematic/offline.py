"""Portable CLI. Input is a physical circuit, outputs are offline-only until separately bound."""

import argparse
import contextlib
import io
import json
import os
import re
import sys
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from atlas import reconcile
from audit import review
from automatic import plan_auto, prepared_inputs, signature
from catalogue import SKILL, collect, listing, load, snapshot
from circuit import Issue, compile_circuit, require
from layout import Drawing, box
from live import dump, read
from recognize import recognize
from visual import evaluate

COMMANDS = ("new", "parts", "learn", "measure", "analyze", "solve", "check", "bind", "apply-live", "import-parts")


def result(path, value):
    tmp = path.with_suffix(".tmp")
    dump(tmp, value)
    os.replace(tmp, path)


def unique(pairs):
    item = {}
    for key, v in pairs:
        require(
            key not in item, "DUPLICATE", key, "JSON 中存在重复键", "合并重复的位号、脚号或其他字段后重试"
        )
        item[key] = v
    return item


def read_source(root):
    src = root / "circuit.json"
    require(
        src.is_file(), "INPUT", str(src), "缺少 circuit.json", "在空目录用 new 初始化，或放入你的逐脚连接表"
    )
    try:
        doc = json.loads(
            src.read_bytes(),
            object_pairs_hook=unique,
            parse_constant=lambda k: (_ for _ in ()).throw(ValueError(k)),
        )
    except json.JSONDecodeError as exc:
        raise Issue(
            "JSON", f"{src.name}:{exc.lineno}:{exc.colno}", exc.msg, "修正 JSON 语法，去掉注释和尾随逗号"
        ) from exc
    c = compile_circuit(doc, load(root))
    return c, signature([doc, c.cards])


def verify(c, plan, intent):
    """Derive terminal geometry from the library again. Verify visible labels and actual islands."""
    d = Drawing(c.spec, c.geometry, plan["frames"])
    require(set(plan["parts"]) == set(d.refs), "INVENTORY", "drawing", "器件清单不符", "重新 solve")
    for z, roles in c.spec["intent"]["roles"].items():
        d.area(z)
        for role, k in roles.items():
            p = plan["parts"][k]
            d.put(
                role,
                p["x"],
                p["y"],
                (-p["rotation"] if p.get("mirror") else p["rotation"]) % 360,
                p.get("mirror", False),
            )
    require(
        signature(d.parts) == signature(plan["parts"]) and signature(d.pins) == signature(plan["pins"]),
        "GEOMETRY",
        "drawing",
        "图面与已测量的本体、方向或物理端子不一致",
        "检查库证据后重新 solve",
    )
    expected = {}
    from layout import topology

    nets = topology(c.spec)
    for item in c.spec["connectivity"]["components"]:
        k = item["id"]
        for pin in item["pins"]:
            n = pin["number"]
            physical = k.split("__")[0] + "." + n
            state = c.physical_pins[physical]
            require(
                (state == "!NC") == bool(pin.get("noConnected"))
                and (state == "!OPEN") == (pin.get("connectionState") == "unconnected"),
                "PIN_STATE",
                physical,
                "NC 或留空状态与冻结表不同",
                "核查物理端子",
            )
            expected[physical] = nets.get(k + "." + n, "!NC" if pin.get("noConnected") else "!OPEN")
    require(
        expected == c.physical_pins,
        "PROJECTION",
        "parts",
        "物理引脚与编译目标不同",
        "核对单元映射和实际脚表",
    )
    r = review(c.spec, plan, texts={"items": plan["predicted"]})
    quality = evaluate(c.spec, intent, plan)
    if "agentLayout" in c.spec["intent"]:
        from design_intent import check_page
        violations = check_page(c.spec["intent"]["agentLayout"], plan)
        require(not violations, "DESIGN_INTENT", "drawing", str(violations), "检查分区顺序与器件朝向")
    require(
        not r["errors"] and not quality["errors"],
        "AUDIT",
        "drawing",
        str((r["errors"] + quality["errors"])[:4]),
        "核对功能边界、主路径与外围归属",
    )
    from audit import contains
    from geometry import flag_caption

    for mark in plan["marks"]:
        bounds = plan["frames"][mark["zone"]]["rect"]
        require(
            contains(bounds, flag_caption(mark)),
            "CAPTION",
            mark["net"],
            "电源标记的文字超出分区",
            "调整分区或选择其他候选",
        )
    projected = reconcile(c.spec, {"page": plan})
    return dict(
        **projected,
        parts=len(c.cards),
        symbols=len(d.parts),
        nc=sum(v == "!NC" for v in c.physical_pins.values()),
        open=sum(v == "!OPEN" for v in c.physical_pins.values()),
        crossings=len(r["crossings"]),
        length=r["length"],
        markReadability=quality["markReadability"],
        warnings=r["warnings"] + quality["warnings"],
        exceptions=plan["exceptions"],
    )


def checksums(base):
    return {
        f: sha256((base / f).read_bytes()).hexdigest()
        for f in (
            "circuit.json",
            "design.json",
            "intent.json",
            "output/review.html",
            "output/drawing.json",
            "output/candidates.json",
            "output/schematic.svg",
            "output/sheet.svg",
            "analysis.json",
            "recognition.json",
            *sorted(p.relative_to(base).as_posix() for p in (base / "output").glob("candidate-*.json")),
        )
    }


def run_dir(root, digest):
    runs = root / "runs"
    runs.mkdir(exist_ok=True)
    base = runs / (digest[:10] + "-" + uuid4().hex[:12])
    base.mkdir()
    return base


def checked_report(root):
    from proof8 import legacy

    if "pages" in read(root / "circuit.json"):
        from folio import verified

        return verified(root)[1]
    c, d = read_source(root)
    return legacy(root, c, check(root, c, d))


def solve(root, c, digest, pick):
    from sheet_preview import render

    intent, trace, prepared = recognize(c)
    base = run_dir(root, digest)
    dump(base / "circuit.json", c.source)
    dump(base / "design.json", c.spec)
    dump(base / "intent.json", intent)
    dump(base / "analysis.json", c.analysis)
    dump(base / "recognition.json", trace)
    (base / "evidence").mkdir()
    h = sha256((base / "design.json").read_bytes()).hexdigest()
    (base / "evidence/design.sha256").write_text(h)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            plan = plan_auto(base, pick=pick, prepared=prepared, cached=c.search)
    except ValueError as e:
        fail = Issue("PAGE", "zones", str(e), "检查每个功能区的尺寸、标题栏与候选编号。不要拆开匿名网")
        if "insufficient space" in str(e) and c.source.get("paper", "A4") == "A4":
            fail.detail["fix"] = (
                '若目标允许换纸，可在 circuit.json 顶层加入 "paper":"A3" 后重新 solve。固定 A4 时按真实接口分组，保持局部反馈和匿名网完整'
            )
        diag = base / "output/candidates.json"
        if diag.exists():
            fail.detail["diagnostics"] = diag.relative_to(root).as_posix()
        raise fail from e
    plan = read(base / "output/drawing.json")
    intent = read(base / "intent.json")
    prepared_inputs(c.spec, intent, c.geometry, c.sizes, c.shapes)
    stats = verify(c, plan, intent)
    log = read(base / "output/candidates.json")
    winner = next(t for t in log["candidates"] if t.get("candidate") == plan["candidate"])
    for record in trace:
        record["selected"] = winner["methods"][record["zone"]]
    dump(base / "recognition.json", trace)
    review_row = dict(
        id="drawing",
        short="本次求解",
        title=c.source.get("title", "离线原理图"),
        input=c.source,
        paper=c.source.get("paper", "A4"),
        inventory=stats,
        algorithms={z["title"]: z["selected"] for z in trace},
        preview=render(c, plan),
        selected=plan["candidate"],
        manual=pick is not None,
        analysis=c.analysis,
        candidates=[],
        sheet=render(c, plan, full=True),
    )
    for rec in sorted((r for r in log["candidates"] if "candidate" in r), key=lambda r: r["candidate"]):
        i = rec["candidate"]
        item = read(base / f"output/candidate-{i}.json")
        reading = rec["reading"]
        review_row["candidates"].append(
            dict(
                id=i,
                decision=rec["decision"],
                reading=reading,
                rank=dict(zip(log["order"], rec["rank"])),
                frames=item["frames"],
                interfaces=rec["interfaces"],
                preview=render(c, item) if i != plan["candidate"] else "",
                sheet=render(c, item, full=True) if i != plan["candidate"] else "",
            )
        )
    (base / "output/schematic.svg").write_text(review_row["preview"], encoding="utf8")
    (base / "output/sheet.svg").write_text(review_row["sheet"], encoding="utf8")
    html = (SKILL / "assets/review.html").read_text(encoding="utf8")
    payload = json.dumps([review_row], ensure_ascii=False).replace("<", r"\u003c")
    (base / "output/review.html").write_text(html.replace("/*DATA*/", payload), encoding="utf8")
    from topology_guide import collect_fallback_warnings

    fb_warnings = collect_fallback_warnings(
        review_row["algorithms"],
        c.analysis["zones"],
        c.graph,
    )
    name = base.relative_to(root).as_posix()
    return dict(
        status="offline_pass",
        liveVerified=False,
        analysis=name + "/analysis.json",
        inferred=c.analysis["inferred"],
        source=digest,
        paper=c.source.get("paper", "A4"),
        run=name,
        review=name + "/output/review.html",
        preview=name + "/output/schematic.svg",
        sheet=name + "/output/sheet.svg",
        inventory=stats,
        algorithms=review_row["algorithms"],
        fallbackWarnings=fb_warnings,
        candidate=plan["candidate"],
        feasible=sum("candidate" in row for row in log["candidates"]),
        files=checksums(base),
        next="打开 review 逐网检查，再用 check 复核。试画前仅对新的授权页面使用 bind。",
    )


def check(root, c, digest):
    f = root / "result.json"
    msg = "先运行 solve，检查 result.json 中的诊断"
    require(f.is_file(), "UNSOLVED", "result.json", "没有可复核结果", msg)
    r = read(f)
    require(
        r.get("status") == "offline_pass" and r.get("source") == digest,
        "STALE",
        "result.json",
        "输入已变化或上次求解失败",
        msg,
    )
    base = (root / r["run"]).resolve()
    require(
        base.parent == (root / "runs").resolve() and checksums(base) == r["files"],
        "ARTIFACT",
        "run",
        "输出文件已变化",
        msg,
    )
    require(read(base / "analysis.json") == c.analysis, "ANALYSIS", "analysis.json", "识别结果已变化", msg)
    intent = read(base / "intent.json")
    require(read(base / "circuit.json") == c.source, "TARGET", "circuit.json", "输入快照不一致", msg)
    for field, file in (("review", "review.html"), ("preview", "schematic.svg"), ("sheet", "sheet.svg")):
        require(r.get(field) == r["run"] + "/output/" + file, "ARTIFACT", field, "预览路径已变化", msg)
    require(read(base / "design.json") == c.spec, "TARGET", "design.json", "目标不一致", msg)
    prepared_inputs(c.spec, intent, c.geometry, c.sizes, c.shapes)
    stats = verify(c, read(base / "output/drawing.json"), intent)
    require(signature(stats) == signature(r["inventory"]), "CHECK", "inventory", "重新核验的结果不同", msg)
    return r


def bind(args, c, replay):
    from copy import deepcopy

    explicit = c.spec["intent"].get("connectionIntent", {})
    require(not explicit.get("ports") and not explicit.get("aliases"), "SCOPED_NATIVE_UNSUPPORTED",
            "connectionIntent", "Single-page bind cannot verify external peers or native alias symbols.",
            "Review the offline result without binding it to a live document.")
    root = args.workspace
    dest = args.out.resolve()
    for key, value in [("project", args.project), ("doc", args.doc)]:
        require(
            re.fullmatch("[a-fA-F0-9]{16,32}", value),
            "BINDING",
            key,
            "需要真实目标 UUID",
            "查看授权的独立空页身份",
        )
    require(
        not dest.exists() and not (root / "runs").resolve() in dest.parents,
        "DESTINATION",
        str(dest),
        "需要全新的独立目录",
        "--out 指向一个尚不存在的施工目录",
    )
    spec = deepcopy(c.spec)
    spec["connectivity"].update(projectId=args.project, documentId=args.doc)
    spec["board"] = dict(pages={dest.name: args.doc})
    require(
        args.sheet or c.source.get("paper", "A4") == "A4",
        "SHEET",
        "--sheet",
        "A3 预览采用参考图纸尺寸",
        "请提供授权页的 sch sheet-geometry --json 回执",
    )
    if args.sheet:
        sheet = read(args.sheet)
        ctx = sheet.get("context")
        require(
            sheet.get("ok")
            and (not ctx or (ctx["projectUuid"], ctx["documentUuid"]) == (args.project, args.doc)),
            "SHEET",
            "--sheet",
            "图框回执不匹配",
            "使用目标页的 sch sheet-geometry --json 原始回执",
        )
        geo = sheet["result"]
        spec["intent"].update(
            sheet=list(box(geo["sheet"]["bbox"])),
            keepouts=[list(box(k["bbox"])) for k in geo["keepouts"] if k["hard"]],
        )
    intent = read(root / replay["run"] / "intent.json")
    inner = [r for r, card in c.cards.items() if any("enclosure" in u for u in card["units"])]
    if inner:
        spec["enclosedRefs"] = inner
    dest.mkdir(parents=True)
    (dest / "evidence").mkdir()
    dump(dest / "design.json", spec)
    dump(dest / "intent.json", intent)
    (dest / "evidence/design.sha256").write_text(sha256((dest / "design.json").read_bytes()).hexdigest())
    guide = dict(
        status="unmeasured",
        source=replay["source"],
        project=args.project,
        doc=args.doc,
        stageTransport="mcp" if spec.get("instances") else "cli",
        wireTransport="mcp" if inner else "cli",
        needsSelection=inner,
        inferred=c.spec["intent"].get("inferred", {}),
        carryNotes="按重算后 drawing.json 的 notes 添加推测归属文字，核实原生文字与分区，确认前保留警告。",
        next="核对授权的独立空页。先 --stage-only 实测，再 plan、apply --dry-run。未复制任何旧页面导线或坐标。",
    )
    dump(dest / "handoff.json", guide)
    dump(dest / "analysis.json", c.analysis)
    return guide


def main(argv):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(
        prog="python -B skill/scripts/schematic " + argv[0], description="离线原理图工具，不访问 EDA"
    )
    action = argv[0]
    if action == "parts":
        p.add_argument("query", nargs="?", default="")
        p.add_argument("--workspace", type=Path)
    else:
        p.add_argument("workspace", type=Path)
    if action == "new":
        p.add_argument(
            "--example", choices=sorted(f.stem for f in (SKILL / "examples").glob("*.json")), default="bank"
        )
    if action == "import-parts":
        p.add_argument("--from", dest="source", type=Path, required=True)
    if action == "check":
        p.add_argument("--report", action="store_true")
        p.add_argument("--compare", type=Path)
    if action == "new":
        p.add_argument("--board", action="store_true")
    if action == "solve":
        p.add_argument("--pages", nargs="+")
        p.add_argument("--candidate", type=int)
    if action == "bind":
        p.add_argument("--project", required=True)
        p.add_argument("--doc", required=True)
        p.add_argument("--out", type=Path, required=True)
        p.add_argument("--sheet", type=Path)
    if action == "apply-live":
        p.add_argument("--project", required=True)
        p.add_argument("--doc", help="单页目标文档 UUID（与 --page-docs 二选一）")
        p.add_argument("--page-docs", help="多页实绘映射，如 P1=uuid1,P2=uuid2")
        p.add_argument("--window")
        p.add_argument("--page", help="单 --doc 实绘多页工程时的目标页 ID")
        p.add_argument("--clear-first", action="store_true", help="显式允许先清空目标页后再实绘")
        p.add_argument("--out", type=Path, help="实绘验证报告与导图输出目录")
        p.add_argument("--apply-frames", action="store_true", help="同时绘制模块虚线框与分区标题")
        p.add_argument("--mark-open-nc", action="store_true", help="将 !OPEN 引脚一并标为非连接 X")
        p.add_argument("--strict", action="store_true", help="对 sch gate 启用严格模式")
    if action == "learn":
        p.add_argument("--from", dest="measured", type=Path, required=True)
    if action == "measure":
        p.add_argument("--project", required=True)
        p.add_argument("--doc", required=True)
        p.add_argument("--window")
        p.add_argument("--parts", help="逗号分隔的 LCSC 料号或器件名；省略时从 circuit.json 读取未收录器件")
        p.add_argument("--refresh", action="store_true")
    a = p.parse_args(argv[1:])
    root = a.workspace.resolve() if a.workspace else None
    if root:
        a.workspace = root
    record = False

    def emit(x):
        print(json.dumps(x, ensure_ascii=False, indent=2))

    try:
        if action == "parts":
            matches = listing(load(root), a.query)
            emit(matches)
            return 0 if matches else 1
        if action == "new":
            require(
                not root.exists() or (root.is_dir() and not any(root.iterdir())),
                "EXISTS",
                str(root),
                "目录非空",
                "请选择空目录，新建不会覆盖已有工程",
            )
            root.mkdir(parents=True, exist_ok=True)
            with (root / "circuit.json").open("x", encoding="utf8") as f:
                if a.board:
                    from folio import example

                    json.dump(example(), f, ensure_ascii=False, indent=2)
                else:
                    f.write((SKILL / "examples" / (a.example + ".json")).read_text(encoding="utf-8-sig"))
            emit(
                dict(
                    status="example",
                    workspace=str(root),
                    example=a.example,
                    next="编辑 circuit.json，运行 solve",
                )
            )
            return 0
        require(
            root.is_dir() and not (root / "design.json").exists() and not (root / "board.json").exists(),
            "WORKSPACE",
            str(root),
            "需要独立的离线目录",
            "已有 design.json 的工程继续用 plan。新目录用 new",
        )
        if action == "import-parts":
            from evidence8 import ingest

            msg=ingest(root, a.source.resolve())
            emit(msg)
            return 2 if msg["status"]=="blocked" else 0
        if action == "measure":
            from live_parts import measure_parts

            codes = [x.strip() for x in a.parts.split(",") if x.strip()] if a.parts else None
            emit(
                measure_parts(
                    root,
                    codes,
                    project=a.project,
                    doc=a.doc,
                    window=a.window,
                    refresh=a.refresh,
                )
            )
            return 0
        if action == "apply-live":
            from live_apply import apply_live, apply_live_board

            if a.page_docs:
                mapping = {}
                for pair in a.page_docs.split(","):
                    if "=" not in pair:
                        raise ValueError(f"--page-docs 格式应为 页ID=文档UUID，收到: {pair!r}")
                    k, v = pair.split("=", 1)
                    mapping[k.strip()] = v.strip()
                rep = apply_live_board(
                    root,
                    mapping,
                    project=a.project,
                    window=a.window,
                    clear_first=a.clear_first,
                    out_dir=a.out,
                    apply_frames=a.apply_frames,
                    mark_open_nc=a.mark_open_nc,
                    strict=a.strict,
                )
            else:
                require(
                    bool(a.doc),
                    "DOC",
                    "apply-live",
                    "必须传入 --doc 或 --page-docs",
                    "单页实绘请传 --doc <uuid>，多页工程请传 --page-docs 页ID=文档UUID",
                )
                rep = apply_live(
                    root,
                    project=a.project,
                    doc=a.doc,
                    window=a.window,
                    page=a.page,
                    clear_first=a.clear_first,
                    out_dir=a.out,
                    apply_frames=a.apply_frames,
                    mark_open_nc=a.mark_open_nc,
                    strict=a.strict,
                )
            emit(rep)
            return 0 if rep["liveVerified"] else 2
        if action == "learn":
            cards = load(root)
            extra = collect(a.measured.resolve())
            additions = {}
            for k, v in extra.items():
                require(
                    k not in cards or cards[k] == v,
                    "CARD_COLLISION",
                    k,
                    "同一料号存在不同测量",
                    "核对 UUID、封装和脚表",
                )
                if k not in cards:
                    additions[k] = v
            local = root / "parts.json"
            result(local, snapshot({**(read(local)["parts"] if local.exists() else {}), **additions}))
            emit(dict(added=sorted(additions), next="用 parts --workspace <目录> 查询新器件"))
            return 0
        record = action == "solve" and (root / "circuit.json").is_file()
        if record:
            previous = root / "result.json"
            if previous.is_file():
                last = read(previous)
                if last.get("status") in ("offline_pass", "partial_pass"):
                    result(root / "last-success.json", last)
            result(previous, dict(status="solving", liveVerified=False))
        if (root / "circuit.json").exists() and "pages" in read(root / "circuit.json"):
            from folio import dispatch

            out = dispatch(root, action, a)
            emit(out)
            return 2 if out["status"] == "blocked" else 0
        if getattr(a, "pages", None):
            raise Issue("PAGES", "pages", "单页输入没有分页声明", "使用 new --board 创建多页工程")
        c, digest = read_source(root)
        if action == "analyze" and "topology" not in c.analysis:
            from agent_topology import describe
            c.analysis["topology"] = describe(c.graph, c.zones)
        if action in ("analyze", "solve"):
            result(root / "analysis.json", dict(source=digest, **c.analysis))
            if action == "analyze":
                emit(
                    dict(
                        status="analyzed",
                        path="analysis.json",
                        zones=c.analysis["zones"],
                        feedback=len(c.graph.loops),
                        inferred=c.analysis["inferred"],
                        missing=c.analysis["missing"],
                        topologyAdvice=c.analysis.get("topologyAdvice"),
                    )
                )
                return 0
        if action == "solve":
            r = solve(root, c, digest, a.candidate)
            result(root / "result.json", r)
        else:
            r = check(root, c, digest)
            if action == "check":
                if a.report or a.compare:
                    from proof8 import export, legacy

                    r.update(
                        export(
                            root,
                            legacy(root, c, r),
                            checked_report(a.compare.resolve()) if a.compare else None,
                        )
                    )
                r = dict(
                    r,
                    next="已按当前输入重建逐脚分区。打开 review 或查看 preview 和 sheet，保留 circuit.json 用于独立复验。",
                )
            if action == "bind":
                emit(bind(a, c, r))
                return 0
        emit({k: v for k, v in r.items() if k not in ("files", "source")})
        return 0
    except (
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AssertionError,
        OSError,
        StopIteration,
        AttributeError,
    ) as exc:
        problem = (
            exc.detail
            if isinstance(exc, Issue)
            else dict(
                code="INVALID",
                at=action,
                message=str(exc) or type(exc).__name__,
                fix="核对器件脚号、测量证据和功能分组。见 skill/start.md",
            )
        )
        if isinstance(exc, OSError):
            problem = dict(
                code="WORKSPACE_IO",
                at=str(exc.filename or root),
                message=str(exc),
                fix="检查工作目录、写权限和磁盘空间。可把 circuit.json 与 parts.json 复制到可写空目录重试。",
            )
        failure = dict(status="blocked", liveVerified=False, problem=problem)
        if record:
            with contextlib.suppress(OSError):
                result(root / "result.json", failure)
                log = root / "failures"
                log.mkdir(exist_ok=True)
                result(log / (uuid4().hex + ".json"), failure)
        emit(failure)
        return 2
