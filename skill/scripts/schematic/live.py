"""Serial, fail-closed EasyEDA CLI transport. Persist each receipt before parsing."""

import datetime
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path


def find_easyeda():
    """Locate the easyeda CLI executable even when ~/.local/bin is not on PATH."""
    env = os.environ.get("EASYEDA_BIN")
    if env and Path(env).is_file():
        return env
    found = shutil.which("easyeda")
    if found:
        return found
    for name in ("easyeda.exe", "easyeda"):
        candidate = Path.home() / ".local" / "bin" / name
        if candidate.is_file():
            return str(candidate)
    raise FileNotFoundError("未找到 easyeda CLI，请确认已安装到 PATH 或 ~/.local/bin/easyeda.exe")


def read(path):
    return json.loads(Path(path).read_bytes())


def dump(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


class Session:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.spec = read(self.root / "design.json")
        self.ir = self.spec["connectivity"]
        self.project = self.ir["projectId"]
        self.doc = self.ir["documentId"]
        self.log = self.root / "evidence" / datetime.datetime.now().strftime("%m%d-%H%M%S-%f")
        self.seq = 0

    def start_log(self):
        if not self.seq:
            self.log.mkdir(parents=True)
            print(self.log, flush=True)

    def guard(self):
        digest = hashlib.sha256((self.root / "design.json").read_bytes()).hexdigest()
        if (
            digest != (self.root / "evidence/design.sha256").read_text().strip()
            or read(self.root / "design.json") != self.spec
        ):
            raise ValueError("target hash mismatch")

    def run(self, *args, write=False, raw=False):
        a = [find_easyeda(), *map(str, args), "--project", self.project]
        if write:
            self.guard()
            a += ["--doc", self.doc]
        self.start_log()
        self.seq += 1
        base = self.log / f"{self.seq:03}-{args[1]}"
        dump(str(base) + ".command.json", a)
        res = subprocess.run(a, capture_output=True, check=False, cwd=self.root, timeout=125)
        Path(str(base) + ".json").write_bytes(res.stdout)
        if res.stderr:
            Path(str(base) + ".stderr").write_bytes(res.stderr)
        if res.returncode:
            raise RuntimeError(
                (
                    args[:3],
                    res.returncode,
                    res.stderr.decode("utf8", "replace")[-500:],
                    res.stdout.decode("utf8", "replace")[:550],
                )
            )
        if raw:
            return res.stdout.decode()
        d = json.loads(res.stdout)
        ctx = d.get("context", {})
        if ctx and (ctx.get("projectUuid"), ctx.get("documentUuid")) != (self.project, self.doc):
            raise ValueError(ctx)
        r = d.get("result", d)
        if d.get("ok") is False or (
            isinstance(r, dict)
            and (r.get("partial") or r.get("verified") is False or r.get("success") is False)
        ):
            raise ValueError(str(r)[:400])
        return r

    def observe(self, name=None, identity=False):
        args = [
            "sch",
            "list",
            "--include-pins",
            "--include-bbox",
            "--include-wires",
            "--include-page-primitives",
        ]
        if identity:
            args += ["--include-device-identity"]
        try:
            r = self.run(*args)
        except RuntimeError:
            # A typed read sometimes loses its active identity during library lookup.
            # Never retry a write. Confirm a fresh binding before repeating only this read.
            err = read(self.log / f"{self.seq:03}-list.json").get("error", {})
            if (
                not identity
                or err.get("code") != "INTERNAL_ERROR"
                or err.get("message")
                not in {
                    "Current schematic identity changed during native attribute recovery.",
                    "Error: Network Error!",
                }
            ):
                raise
            self.observe(identity=False)
            r = self.run(*args)
        raw = read(self.log / f"{self.seq:03}-list.json")
        if raw["context"]["documentUuid"] != self.doc or not r["wiresAvailable"]:
            raise RuntimeError("incomplete")
        if name:
            dump(self.root / "evidence" / name, raw)
        from unit_view import symbol_view

        return symbol_view(self.spec, r)

    def stage(self, transport=None):
        from staging import stage

        stage(self, transport)


def mcp_transport(session, mode):
    if mode == "cli":
        return None
    client = Path(__file__).resolve().parents[3] / "assets/jlcmcp/scripts/schematic-client.mjs"

    def invoke(tool=None, args=None):
        if tool:
            session.guard()
        req = {"projectUuid": session.project, "documentUuid": session.doc, "tool": tool, "args": args}
        session.start_log()
        session.seq += 1
        name = session.log / f"{session.seq:03}-mcp"
        dump(str(name) + ".request.json", req)
        r = subprocess.run(
            ["node", str(client)],
            input=json.dumps(req).encode(),
            capture_output=True,
            check=False,
            timeout=100,
        )
        Path(str(name) + ".stderr").write_bytes(r.stderr)
        Path(str(name) + ".json").write_bytes(r.stdout)
        if r.returncode:
            raise RuntimeError(r.stderr.decode("utf8", "replace")[-500:])
        return json.loads(r.stdout)

    try:
        status = invoke()
        if len(status["matches"]) != 1 or not {"sch_draw", "sch_move_attribute", "sch_place_parts"} <= set(
            status["capabilities"]
        ):
            raise RuntimeError("MCP missing tools or unique document")
    except (OSError, RuntimeError, subprocess.TimeoutExpired, ValueError):
        if mode == "mcp":
            raise
        print("MCP unavailable before editing. Using typed CLI.", flush=True)
        return None
    return invoke
