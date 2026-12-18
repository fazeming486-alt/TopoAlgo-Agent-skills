"""python skill/scripts/schematic <observe|plan|preview|apply|verify> <workspace>"""

import argparse
from pathlib import Path

from audit import review
from execute import (
    attributes,
    batches,
    frames,
    nc_marks,
    position,
    save_reload,
    title_block,
)
from live import Session, dump, mcp_transport, read
from planner import preview, select
from verify import verify


def main():
    import sys

    from offline import COMMANDS
    from offline import main as offline_main

    portable = (Path(__file__).resolve().parents[2] / "OFFLINE_ONLY").exists()
    if len(sys.argv) == 1 or sys.argv[1] in ("-h", "--help"):
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        print("""原理图绘制工具   ·   Python 3.11+
离线新建工程
  python -B skill/scripts/schematic new demo --example filter
  python -B skill/scripts/schematic parts C7426
  python -B skill/scripts/schematic analyze demo
  python -B skill/scripts/schematic solve demo
  python -B skill/scripts/schematic check demo
learn 从冻结的测量页扩充器件库，bind 将复核通过的输入导出到新的待测量目录。
以上操作不会访问 EDA。
""")
        if portable or len(sys.argv) == 1:
            return
    if len(sys.argv) > 1 and sys.argv[1] in COMMANDS:
        raise SystemExit(offline_main(sys.argv[1:]))
    if portable:
        print(
            "此独立包仅支持 new、parts、learn、analyze、solve、check、bind。实绘请在完整仓库另行测量。",
            file=sys.stderr,
        )
        raise SystemExit(2)
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="独立离线入口 new、parts、learn、analyze、solve、check、bind。示例 python -B skill/scripts/schematic new demo --example filter",
    )
    parser.add_argument("action", choices=["observe", "plan", "preview", "apply", "verify"])
    parser.add_argument("workspace", type=Path)
    parser.add_argument("--zone", help="Recompute or wire one zone without changing the others")
    parser.add_argument("--transport", choices=["auto", "cli", "mcp"], default="auto")
    parser.add_argument(
        "--stage-only", action="store_true", help="Place a blank-page measurement grid and stop"
    )
    parser.add_argument(
        "--details", action="store_true", help="During apply, reload separately per native region export"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Check saved plan offline without connecting"
    )
    parser.add_argument(
        "--mode", choices=["auto", "recipe"], help="Use declarative intent or legacy project script"
    )
    parser.add_argument("--candidate", type=int, help="Select a retained automatic candidate")
    parser.add_argument(
        "--reconcile-flags",
        action="store_true",
        help="Replace nearby moved flags owned by this execution history",
    )
    parser.add_argument(
        "--replace-from",
        type=Path,
        help="Unwire changed zones using a matching previous drawing and CLI receipts",
    )
    parser.add_argument(
        "--finalize",
        action="store_true",
        help="Verify existing drawing, sync title, save, reopen and export",
    )
    args = parser.parse_args()
    if args.finalize and (
        args.action != "apply"
        or args.zone
        or args.dry_run
        or args.stage_only
        or args.replace_from
        or args.reconcile_flags
    ):
        parser.error("--finalize is only for a complete live drawing")
    if args.replace_from and (
        args.action != "apply" or args.stage_only or args.dry_run or args.reconcile_flags
    ):
        parser.error("--replace-from requires live apply")
    if args.reconcile_flags and (args.action != "apply" or args.stage_only or args.dry_run):
        parser.error("--reconcile-flags requires live apply")
    root = args.workspace.resolve()
    if (
        (root / "circuit.json").is_file()
        or (root / "design.json").is_file()
        and not read(root / "design.json")["connectivity"].get("documentId")
    ):
        parser.error("离线电路请使用 solve / check。用 bind 创建需要重新测量的独立施工目录。")
    if (root / "board.json").is_file() and not (root / "design.json").exists():
        if args.zone or args.replace_from or args.reconcile_flags or args.mode == "recipe":
            parser.error("target a page folder for local changes")
        from board import pages_for

        pages = pages_for(root)
        live = args.action in ("observe", "verify") or (args.action == "apply" and not args.dry_run)
        prepare = live and args.action == "apply" and not (args.stage_only or args.finalize)
        if prepare:
            from argparse import Namespace

            for page in pages:
                process(Namespace(**{**vars(args), "dry_run": True, "details": False}), parser, page)
        for page in pages:
            if live:
                activate(page)
            process(args, parser, page, prepare)
        if prepare:
            args.finalize = True
            for page in pages:
                activate(page)
                process(args, parser, page)
        return
    process(args, parser, root)


def activate(page):
    s = Session(page)
    s.guard()
    s.run("doc", "open", s.doc, raw=True)
    s.observe(identity=False)


def process(args, parser, root, preparing=False):
    for name in ("output", "evidence"):
        (root / name).mkdir(exist_ok=True)
    if args.stage_only and args.action != "apply":
        parser.error("--stage-only belongs to apply")
    if args.details and args.action != "apply":
        parser.error("--details requires apply because it saves and reloads")
    if args.dry_run and (args.action != "apply" or args.stage_only):
        parser.error("--dry-run checks an existing plan")
    if (args.mode or args.candidate is not None) and args.action != "plan":
        parser.error("--mode and --candidate belong to plan")
    if args.action == "plan":
        if args.mode == "auto" or (args.mode is None and (root / "intent.json").exists()):
            from automatic import plan_auto

            plan_auto(root, args.zone, args.candidate)
        else:
            preview(root, select(root, args.zone))
        return
    if args.action == "observe":
        s = Session(root)
        s.observe(identity=True)
        t = s.run("call", "schematic.visible_text.bboxes")
        dump(s.log / "text.json", t)
        s.run("sch", "export-image", "--format", "png", "--out", s.log / "page.png")
        return
    if args.stage_only:
        s = Session(root)
        s.guard()
        s.stage(mcp_transport(s, args.transport))
        return
    plan = read(root / "output/drawing.json")
    if args.action == "preview":
        preview(root, plan)
        return
    if (root / "evidence/design.sha256").read_text().strip() != plan["targetSha256"]:
        raise ValueError("plan was built for another target")
    spec = read(root / "design.json")
    if args.zone and args.zone not in plan["frames"]:
        raise KeyError(args.zone)
    if plan.get("mode") == "auto":
        from automatic import signature

        it = read(root / "intent.json")
        structured = any(z.get("stages") for z in it["zones"].values())
        if signature(it if structured else it["zones"]) != plan["intentSha256"]:
            raise ValueError("intent changed")
    if (root / "evidence/enclosures.json").exists() or any(
        "enclosure" in p for p in plan["parts"].values()
    ):
        from enclosure import bind_profiles

        bind_profiles(root / "evidence", read(root / "evidence/measured.json")["result"], plan)
    preflight = review(spec, plan)
    if plan.get("mode") == "auto" and structured:
        from visual import evaluate

        preflight["errors"].extend(evaluate(spec, it, plan)["errors"])
    if preflight["errors"]:
        raise ValueError(preflight["errors"][:4])
    s = Session(root)
    s.guard()
    if args.dry_run:
        if plan.get("mode") == "auto":
            from automatic import compare_snapshot

            print(compare_snapshot(root, plan))
        print(
            "Offline", len(plan["parts"]), "parts", len(plan["wires"]), "runs", len(plan["marks"]), "flags"
        )
        return
    if args.action == "verify":
        verify(s, plan)
        return
    if args.finalize:
        from execute import check_positions

        data = s.observe(identity=True)
        check_positions(s, data, plan)
        issues = review(s.spec, plan, data, s.run("call", "schematic.visible_text.bboxes"))["errors"]
        if issues:
            raise ValueError(issues[:5])
        if (root / "title.json").exists():
            title_block(s, read(root / "title.json"))
        save_reload(s)
        verify(s, plan, args.details)
        return
    transport = mcp_transport(s, args.transport)
    from enclosure import check_transport

    check_transport(plan, transport, args.zone)
    try:
        if args.replace_from:
            from execute import replace_affected

            replace_affected(s, plan, read(args.replace_from), args.zone)
        if args.reconcile_flags:
            from execute import reconcile_flags

            reconcile_flags(s, plan, args.zone)
        position(s, plan, args.zone)
        nc_marks(s, plan, args.zone)
        attributes(s, plan, transport, args.zone)
        batches(s, plan, args.zone, transport)
        d = s.observe()
        before = review(s.spec, plan, d, s.run("call", "schematic.visible_text.bboxes"))
        if before["errors"]:
            raise ValueError(before["errors"][:4])
        if not args.zone:
            frames(s, plan)
        if not args.zone and (root / "title.json").exists():
            title_block(s, read(root / "title.json"))
        save_reload(s)
        if preparing:
            print("Page saved. Whole-board verification pending.", flush=True)
        else:
            verify(s, plan, args.details)
    except Exception as exc:
        try:
            s.observe()
        except (OSError, ValueError, RuntimeError) as probe:
            exc.add_note(f"Recovery probe: {probe}")
        raise


if __name__ == "__main__":
    main()
