"""Independent CLI contracts. No window, network, repository projects or example placements."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from xml.etree import ElementTree

from audit import edges, islands
from catalogue import SKILL, load
from circuit import Issue
from layout import on
from live import dump, read
from offline import main, read_source, verify


def invoke(*args, code=0):
    buf = io.StringIO()
    with (
        patch("live.Session.run", side_effect=AssertionError("editor access")),
        contextlib.redirect_stdout(buf),
    ):
        rc = main([str(x) for x in args])
    if rc != code:
        raise AssertionError((rc, buf.getvalue()[:560]))
    return json.loads(buf.getvalue())


class Independent(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.w = self.root / "demo"

    def sample(self, key):
        invoke("new", self.w, "--example", key)
        return read(self.w / "circuit.json")

    def test_empty_machine(self):
        home = self.root / "only skill"
        home.mkdir()
        for d in ("assets", "examples"):
            shutil.copytree(SKILL / d, home / d)
        engine = home / "scripts/schematic"
        engine.mkdir(parents=True)
        for f in (SKILL / "scripts/schematic").glob("*.py"):
            if not f.name.startswith("test_"):
                shutil.copyfile(f, engine / f.name)

        def cli(*args, code=0):
            p = subprocess.run(
                [sys.executable, "-B", str(engine), *map(str, args)],
                cwd=self.root,
                env={
                    k: v
                    for k, v in os.environ.items()
                    if k not in ("PYTHONPATH", "PYTHONUTF8", "PYTHONIOENCODING")
                },
                capture_output=True,
                timeout=35,
            )
            self.assertEqual(p.returncode, code, p.stderr.decode("utf8", "replace")[-300:])
            return json.loads(p.stdout) if not code else p.stderr

        self.assertEqual(cli("parts", "C7426")[0]["pins"], 8)
        cli("new", self.w)
        parts = {"R" + str(i): ["C25804", "SUPPLY", f"DATA_{i}"] for i in range(1, 5)}
        parts.update({"C" + str(i): ["C30926", "SUPPLY", "RETURN"] for i in range(1, 4)})
        dump(self.w / "circuit.json", dict(rails=["SUPPLY", "RETURN"], parts=parts))
        r = cli("solve", self.w)
        self.assertEqual(r["inventory"]["pins"], 14)
        self.assertEqual(set(r["algorithms"].values()), {"pulls", "parallel_bank"})
        self.assertEqual(cli("check", self.w)["status"], "offline_pass")
        self.assertFalse(r["liveVerified"])
        cli("apply", self.w, code=2)
        cli("observe", self.w / r["run"], code=2)
        self.assertFalse((self.w / "evidence").exists())

    def test_examples(self):
        for k, parts, pins, algorithms in [
            ("bank", 3, 6, {"parallel_bank"}),
            ("control", 6, 18, {"tapped"}),
            ("interface", 9, 34, {"receptacle", "fan_bank"}),
            ("sensors", 6, 21, {"coupled"}),
            ("supply", 10, 23, {"power_train"}),
            ("filter", 14, 34, {"parallel_bank", "inverting"}),
        ]:
            with self.subTest(k=k):
                w = self.root / k
                invoke("new", w, "--example", k)
                r = invoke("solve", w)
                self.assertEqual(set(r["algorithms"].values()), algorithms)
                self.assertEqual((r["inventory"]["parts"], r["inventory"]["pins"]), (parts, pins))
                self.assertEqual(invoke("check", w)["inventory"], r["inventory"])
                for name in ["sheet", "preview"]:
                    ElementTree.parse(w / r[name])

    def test_rename_change_and_permute(self):
        doc = self.sample("filter")
        renamed = json.loads(
            json.dumps(doc)
            .replace("U3", "U57")
            .replace("$gain", "$middle")
            .replace("BIAS", "REFIN")
            .replace("GND", "COM")
        )
        renamed["parts"] = dict(reversed(list(renamed["parts"].items())))
        renamed["parts"]["C54"] = ["C30926", "+12V", "COM"]
        dump(self.w / "circuit.json", renamed)
        result = invoke("solve", self.w)
        self.assertEqual(result["inventory"]["pins"], 36)
        self.assertEqual(result["inventory"]["crossings"], 0)
        p = read(self.w / result["run"] / "output/drawing.json")
        self.assertEqual(len([k for k in p["pins"] if k.startswith("U57__")]), 8)
        self.assertEqual(p["parts"]["R11"]["y"], p["parts"]["R13"]["y"])
        lines = edges(p)
        ids, _ = islands(lines)

        def at(pin):
            return {i for i, (a, b, *_) in zip(ids, lines) if on(p["pins"][pin][:2], a, b)}

        self.assertEqual(at("R21.1"), at("R20.1"))
        self.assertEqual(at("C23.2"), at("C24.2"))
        self.assertNotEqual(at("R21.2"), at("R20.2"))
        self.assertEqual(at("U57__1.1"), at("R12.1"))
        self.assertEqual(at("U57__2.6"), at("R12.2"))

    def test_nc_and_open(self):
        doc = self.sample("interface")
        doc["parts"]["USB2"][1]["A8"] = "!OPEN"
        dump(self.w / "circuit.json", doc)
        q = invoke("solve", self.w)["inventory"]
        self.assertEqual([q["nc"], q["open"], q["connected"]], [1, 1, 32])

    def test_named_boundary_and_anonymous_cut(self):
        doc = self.sample("filter")
        doc["zones"] = {"bad": ["R10"], "rest": ["U3"]}
        for net in ([], ["$negA"]):
            doc["interfaces"] = net
            dump(self.w / "circuit.json", doc)
            issue = invoke("solve", self.w, code=2)["problem"]
            self.assertIn(issue["code"], ["SPLIT", "INTERFACE"])

    def test_no_stale_or_mutated_artifact(self):
        doc = self.sample("bank")
        r = invoke("solve", self.w)
        f = self.w / r["run"] / "output/drawing.json"
        p = read(f)
        p["pins"]["C1.1"][0] += 10
        dump(f, p)
        self.assertEqual(invoke("check", self.w, code=2)["problem"]["code"], "ARTIFACT")
        with self.assertRaises(Issue):
            verify(read_source(self.w)[0], p, read(f.parent.parent / "intent.json"))
        doc["parts"]["C4"] = ["C30926", "VCC", "GND"]
        dump(self.w / "circuit.json", doc)
        self.assertEqual(invoke("check", self.w, code=2)["problem"]["code"], "STALE")
        doc["parts"]["C4"][0] = "C000999"
        dump(self.w / "circuit.json", doc)
        self.assertEqual(invoke("solve", self.w, code=2)["problem"]["at"], "parts.C4")
        self.assertEqual(read(self.w / "result.json")["status"], "blocked")
        self.assertTrue(f.exists())
        self.assertEqual(invoke("check", self.w, code=2)["problem"]["code"], "PART")

    def test_no_assumed_terminals_or_constants(self):
        doc = self.sample("filter")
        for code, update in [
            ("PIN_SET", lambda d: d["parts"]["U3"][1].pop("5")),
            ("PIN_STATE", lambda d: d["parts"]["U3"][1].update({"5": "NC"})),
            ("ANONYMOUS", lambda d: d["parts"]["U3"][1].update({"5": "$loose"})),
            ("OWNER", lambda d: d.update(owners={"C20": "U3.2"})),
            ("OWNERSHIP", lambda d: d.update(zones={"x1": ["C21"], "x2": ["C21"]})),
            ("UNKNOWN_FIELD", lambda d: d.update(points=[[10, 20]])),
        ]:
            t = deepcopy(doc)
            update(t)
            dump(self.w / "circuit.json", t)
            r = invoke("solve", self.w, code=2)
            self.assertEqual(r["problem"]["code"], code)
        (self.w / "circuit.json").write_text('{"parts":{},"parts":{}}')
        self.assertEqual(invoke("solve", self.w, code=2)["problem"]["code"], "DUPLICATE")

    def test_bound_directory_is_unmeasured(self):
        self.sample("filter")
        r = invoke("solve", self.w)
        target = self.root / "fresh"
        args = ["bind", self.w, "--out", target, "--project", "1" * 32, "--doc", "a" * 16]
        g = invoke(*args)
        self.assertEqual(g["stageTransport"], "mcp")
        self.assertEqual(g["status"], "unmeasured")
        from live import Session

        session = Session(target)
        session.guard()
        self.assertEqual(session.doc, "a" * 16)
        self.assertFalse((target / "output").exists())
        self.assertFalse((target / "evidence/measured.json").exists())
        self.assertFalse("documentId" in read(self.w / r["run"] / "design.json")["connectivity"])
        self.assertEqual(invoke(*args, code=2)["problem"]["code"], "DESTINATION")

    def test_multizone_paper_and_binding(self):
        d = self.sample("mixed")
        d.pop("paper")
        dump(self.w / "circuit.json", d)
        blocked = invoke("solve", self.w, code=2)["problem"]
        self.assertEqual(blocked["code"], "PAGE")
        self.assertTrue((self.w / blocked["diagnostics"]).is_file())
        d["paper"] = "A3"
        dump(self.w / "circuit.json", d)
        r = invoke("solve", self.w)
        self.assertEqual(len(r["algorithms"]), 7)
        self.assertEqual(
            [r["inventory"][k] for k in ("parts", "symbols", "pins", "anonymous", "nc")],
            [39, 40, 112, 12, 2],
        )
        self.assertEqual(invoke("check", self.w)["paper"], "A3")
        args = ["bind", self.w, "--out", self.root / "new", "--project", "1" * 32, "--doc", "2" * 16]
        self.assertEqual(invoke(*args, code=2)["problem"]["code"], "SHEET")
        d["paper"] = "A5"
        dump(self.w / "circuit.json", d)
        self.assertEqual(invoke("solve", self.w, code=2)["problem"]["code"], "PAPER")

    def test_review_freezes_input_and_escapes_names(self):
        doc = self.sample("bank")
        doc["title"] = "</script><b>图纸</b>"
        dump(self.w / "circuit.json", doc)
        r = invoke("solve", self.w)
        f = self.w / r["review"]
        html = f.read_text(encoding="utf8")
        self.assertEqual(html.count("</script>"), 1)
        self.assertNotIn(doc["title"], html)
        self.assertIn("并联电容", html)
        self.assertEqual(read(f.parent.parent / "circuit.json"), doc)
        f.write_text("changed")
        self.assertEqual(invoke("check", self.w, code=2)["problem"]["code"], "ARTIFACT")

    def test_isolated_cards(self):
        data = load()
        for card in data.values():
            for unit in card["units"]:
                self.assertFalse(
                    set(unit) & {"designator", "x", "y", "mirror", "rotation", "primitiveId", "wires"}
                )
                for p in unit["pins"]:
                    self.assertEqual(set(p), {"pinNumber", "pinName", "x", "y", "rotation"})
