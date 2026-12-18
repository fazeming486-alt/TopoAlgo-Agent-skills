"""Offline contracts across packages, channels, rail domains and candidate inspection."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from catalogue import SKILL, load
from circuit import compile_circuit
from live import dump, read
from readability import check_notes, join_interfaces
from semantics import amplifier_channels, pin_semantics
from test_portable import invoke


class Autonomy(TestCase):
    def setUp(self):
        t = TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.w = Path(t.name)

    def submit(self, doc):
        dump(self.w / "circuit.json", doc)
        r = invoke("solve", self.w)
        checked = invoke("check", self.w)
        self.assertEqual(r["inventory"], checked["inventory"])
        run = self.w / r["run"]
        return r, read(run / "output/drawing.json"), read(run / "analysis.json")

    def example(self, n):
        return read(SKILL / "examples" / (n + ".json"))

    def test_semantics(self):
        db = load()
        self.assertGreaterEqual(len(db), 73)
        self.assertNotIn("unknown", [pin_semantics(c)["category"] for c in db.values()])
        for k in ["C7426", "C94590"]:
            self.assertEqual(len(pin_semantics(db[k])["channels"]), 2)
        for k in ["C88733", "C95096"]:
            self.assertEqual(pin_semantics(db[k])["category"], "capacitor")
        self.assertFalse(amplifier_channels({"a": "OUTA", "b": "-INB", "c": "+INA"}))

    def test_analysis_does_not_draw(self):
        d = self.example("supply")
        d.pop("zones")
        dump(self.w / "circuit.json", d)
        r = invoke("analyze", self.w)
        self.assertEqual(len(r["zones"]), 1)
        self.assertFalse((self.w / "runs").exists())
        self.assertIn("power-train", {v["kind"] for v in read(self.w / "analysis.json")["structures"]})
        solved, p, a = self.submit(d)
        self.assertEqual(list(solved["algorithms"].values()), ["power_train"])
        self.assertFalse(next(iter(p["frames"].values()))["outline"])

    def test_multiple_inputs_and_outer_feedback(self):
        d = self.example("filter")
        d["parts"].update(R85=["C31850", "AOUT", "$negA"])
        r, p, a = self.submit(d)
        self.assertIn("outer-feedback", {v["kind"] for v in a["structures"]})
        self.assertFalse(r["inventory"]["errors"])
        del d["parts"]["R85"]
        d["parts"].update(R14=["C25804", "ALT", "$negA"])
        r, p, a = self.submit(d)
        self.assertIn("summing", {v["kind"] for v in a["structures"]})
        log = read(self.w / r["run"] / "output/candidates.json")
        self.assertGreater(log["search"]["distinctOrders"], 1)
        self.assertTrue(all(len(t["rank"]) == len(log["order"]) for t in log["candidates"]))
        self.assertIn("候选", (self.w / r["review"]).read_text(encoding="utf8"))

    def test_serial_arm(self):
        d = self.example("filter")
        d["parts"]["R11"][1] = "$lag"
        d["parts"]["C11"][1] = "$lag"
        r, p, a = self.submit(d)
        self.assertEqual(len(a["loops"]), 2)
        self.assertTrue(any(t.get("seriesArms") for t in a["structures"]))

    def test_ownership(self):
        d = self.example("sensors")
        declared = d.pop("owners")
        r, p, a = self.submit(d)
        self.assertEqual(len(p["notes"]), 2)
        self.assertEqual(len(a["inferred"]), 2)
        self.assertTrue(all(v["alternatives"] for v in a["ownership"].values()))
        handoff = invoke("bind", self.w, "--project", "1" * 32, "--doc", "2" * 32, "--out", self.w / "live")
        self.assertEqual(len(handoff["inferred"]), 2)
        p["notes"][0]["rect"] = next(iter(p["parts"].values()))["bbox"]
        self.assertTrue(check_notes(p, compile_circuit(d, load()).spec)[0])
        d["owners"] = declared
        r, p, a = self.submit(d)
        self.assertFalse(p.get("notes"))
        self.assertFalse(a["inferred"])

    def test_interface_path(self):
        f = {
            "parts": {},
            "frames": {
                "one": dict(rect=[0, 0, 100, 110], outline=False),
                "two": dict(rect=[115, 0, 215, 110], outline=False),
            },
            "wires": [
                dict(zone="one", net="X", points=[[20, 50], [80, 50]], label=True),
                dict(zone="two", net="X", points=[[190, 50], [150, 50]], label=True),
            ],
            "pins": {"R1.1": [20, 50, 0], "R2.1": [190, 50, 180]},
            "marks": [],
        }
        s = {"intent": {"sheet": [0, 0, 215, 110], "keepouts": [], "interfaces": ["X"]}}
        self.assertEqual(join_interfaces(s, f)[0]["decision"], "joined")
        self.assertEqual(sum(w["label"] for w in f["wires"]), 1)
        self.assertEqual(len(f["wires"]), 3)

    def test_hints(self):
        d = self.example("filter")
        d["hints"] = dict(inputs=["AIN"], outputs=["AOUT"], framing="open", shared=["C20", "C21"])
        r, p, a = self.submit(d)
        self.assertTrue(any(i["kind"] == "declared" for i in a["flow"]))
        self.assertFalse(any(f["outline"] for f in p["frames"].values()))
        d["hints"]["outputs"] = ["nonexistent"]
        dump(self.w / "circuit.json", d)
        self.assertEqual(invoke("analyze", self.w, code=2)["problem"]["code"], "ENDPOINT")

    def test_caps_stay_local(self):
        d = self.example("sensors")
        d.pop("owners")
        d["parts"]["C70"] = ["C30926", "VDD", "GND"]
        r, p, a = self.submit(d)
        self.assertEqual(list(r["algorithms"].values()), ["coupled"])
        self.assertEqual(len(p["notes"]), 3)
