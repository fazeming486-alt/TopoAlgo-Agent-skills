"""Offline acceptance gates. Copy no layouts, recipes or page screenshots into a clean run."""

import hashlib
import io
import itertools
import random
import shutil
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from audit import review, scene
from automatic import inputs, pack, plan_auto, verification_inputs
from execute import verify_zone
from geometry import lettering, shape
from layout import bounds, intersects
from live import dump, read
from orthogonal import escape, search

ROOT = Path(__file__).resolve().parents[3] / "project"


def fixture(temp, ab):
    dest = Path(temp)
    (dest / "evidence").mkdir()
    for name in [
        "design.json",
        "intent.json",
        "evidence/design.sha256",
        "evidence/measured.json",
        "evidence/sheet.json",
        "evidence/metrics.json",
    ]:
        shutil.copyfile(ROOT / f"auto-{ab}" / name, dest / name)
    return dest


def freeze(root, spec):
    dump(root / "design.json", spec)
    (root / "evidence/design.sha256").write_text(
        hashlib.sha256((root / "design.json").read_bytes()).hexdigest()
    )


def generate(root, **kw):
    with (
        patch("planner.load_recipe", side_effect=AssertionError("legacy code")),
        redirect_stdout(io.StringIO()),
    ):
        plan_auto(root, **kw)
    return read(root / "output/drawing.json")


class Solver(unittest.TestCase):
    def test_cleanroom_and_native(self):
        for ab in ("a", "b"):
            with self.subTest(circuit=ab), TemporaryDirectory() as temp:
                r = fixture(temp, ab)
                p = generate(r)
                self.assertEqual(p, read(ROOT / f"auto-{ab}/output/drawing.json"))
                spec = read(r / "design.json")
                report = read(ROOT / f"auto-{ab}/output/verify.json")
                folder = ROOT / f"auto-{ab}" / report["source"]
                listing, metrics = verification_inputs(folder)
                native = read(listing)["result"]
                texts = read(metrics)["result"]
                result = review(spec, p, native, texts)
                self.assertFalse(result["errors"])
                self.assertTrue(all(report[k]["passed"] for k in ["drc", "bridge-check"]))
                for key, targets in p["attrs"].items():
                    ref = p["parts"][key]["ref"]
                    for k, xy in targets.items():
                        c = next(t for t in native["components"] if t.get("designator") == ref)
                        a = next(
                            t
                            for t in native["pagePrimitives"]["attributes"]
                            if t["ParentPrimitiveId"] == c["primitiveId"] and t["Key"] == k
                        )
                        self.assertEqual([a["X"], a["Y"]], xy)
                enet = read(ROOT / f"auto-{ab}/output/netlist.enet")
                manufactured = {
                    (c["props"]["Designator"], t["number"]): t["net"]
                    for c in enet["components"].values()
                    for t in c["pinInfoMap"].values()
                }
                actual = {
                    (c["designator"], t["pinNumber"]): t["net"]
                    for c in native["components"]
                    if c["componentType"] == "part"
                    for t in c["pins"]
                }
                self.assertEqual(actual, manufactured)
                self.assertEqual(report["netlistPins"], result["pins"])
                self.assertEqual(len(p["parts"]), 34)
                if ab == "a":
                    self.assertLessEqual(len(result["crossings"]), 11)
                    self.assertLessEqual(result["marked"], 15)
                groups = scene(native)
                for z in p["frames"]:
                    verify_zone(spec, p, z, groups)
                if ab == "a":
                    self.assertTrue(report["check"]["passed"])
                    self.assertFalse(report["errors"])
                else:
                    # No waiver in verify. Ensure the raw failed check and its two exact findings are retained.
                    self.assertFalse(report["check"]["passed"])
                    self.assertEqual([e[0] for e in report["errors"]], ["check"])
                    findings = [
                        (v["type"], v["designator"], sorted(v["pins"]))
                        for v in report["errors"][0][1]
                        if v["level"] != "info"
                    ]
                    self.assertCountEqual(
                        findings,
                        [
                            ("floating-pin", "LCD1", ["1", "2", "9"]),
                            ("polarity-convention-outlier", "C9", ["1", "2"]),
                        ],
                    )
                    self.assertEqual(report["drc"]["summary"]["warn"], 1)
                self.assertGreaterEqual(len(read(r / "output/candidates.json")["candidates"]), 3)

    def test_stage_translation_rotation_and_order(self):
        with TemporaryDirectory() as temp:
            r = fixture(temp, "a")
            rng = random.Random(238)
            spec = read(r / "design.json")
            for k in ["components", "connections", "nets"]:
                rng.shuffle(spec["connectivity"][k])
            freeze(r, spec)
            file = r / "evidence/measured.json"
            m = read(file)
            rng.shuffle(m["result"]["components"])
            for c in m["result"]["components"]:
                if c["componentType"] != "part":
                    continue
                angle = rng.choice([0, 90, 180, 270])
                bbox, pins = shape(c, angle)
                x, y = rng.randint(-5000, 5000), rng.randint(-5000, 5000)
                c.update(rotation=angle, x=x, y=y)
                c["bbox"] = dict(
                    zip(
                        ["minX", "minY", "maxX", "maxY"],
                        [x + bbox[0], y + bbox[1], x + bbox[2], y + bbox[3]],
                    )
                )
                for t in c["pins"]:
                    a, b, ang = pins[t["pinNumber"]]
                    t.update(x=x + a, y=y + b, rotation=ang)
            dump(file, m)
            p = generate(r)
            reference = read(ROOT / "auto-a/output/drawing.json")
            for k in ("parts", "pins", "marks", "frames", "attrs", "wires"):
                self.assertEqual(p[k], reference[k], k)

    def test_rename_and_isolate(self):
        with TemporaryDirectory() as temp:
            r = fixture(temp, "a")
            spec = read(r / "design.json")
            names = {v["name"]: "N" + v["name"][1:] for v in spec["connectivity"]["nets"]}
            for v in spec["connectivity"]["nets"]:
                v["name"] = names[v["name"]]
            for k in ("signals", "rails"):
                spec["intent"][k] = [names[n] for n in spec["intent"][k]]
            # Use a one-to-one prefix mapping to avoid reference collisions.
            src = read(ROOT / "auto-a/design.json")
            for c, orig in zip(spec["connectivity"]["components"], src["connectivity"]["components"]):
                c["ref"] = "X" + orig["ref"]
            for key in ("metrics", "measured"):
                path = r / f"evidence/{key}.json"
                data = read(ROOT / "auto-a/evidence" / path.name)
                for t in data["items"] if key == "metrics" else data["result"]["components"]:
                    if t.get("designator") and t.get("componentType") == "part":
                        t["designator"] = "X" + t["designator"]
                dump(path, data)
            intent = read(r / "intent.json")
            for v in intent["zones"].values():
                if "mainPath" in v:
                    v["mainPath"] = [names.get(n, n) for n in v["mainPath"]]
            dump(r / "intent.json", intent)
            freeze(r, spec)
            plan = generate(r)
            other = generate(r, zone="env")
            self.assertEqual(other["parts"], plan["parts"])
            for key in ("wires", "marks"):
                self.assertEqual(
                    [w for w in other[key] if w["zone"] != "env"],
                    [w for w in plan[key] if w["zone"] != "env"],
                )

    def test_passive_only_from_intent(self):
        from test_schematic import branch_sample

        parts = read(ROOT / "auto-a/evidence/measured.json")["result"]["components"]
        for count in range(2, 9):
            with self.subTest(branches=count), TemporaryDirectory() as temp:
                r = fixture(temp, "a")
                spec, _, _ = branch_sample(count, True, "AUX")
                elements = []
                metrics = []
                for i, c in enumerate(spec["connectivity"]["components"]):
                    ref = c["ref"]
                    symbol = next(t for t in parts if t.get("designator") == ref[0] + "1").copy()
                    symbol["designator"] = ref
                    orientation = 180 if (i // 2) % 2 else 0
                    symbol["pins"] = [
                        dict(
                            t,
                            rotation=(t["rotation"] + orientation) % 360,
                            x=symbol["x"]
                            + (1 if (t["rotation"] + orientation) % 360 == 0 else -1)
                            * (20 + 5 * (count % 2)),
                        )
                        for t in symbol["pins"]
                    ]
                    elements.append(symbol)
                    for key in ("Name", "Designator"):
                        metrics.append(
                            {
                                "componentType": "part",
                                "designator": ref,
                                "key": key,
                                "bbox": {"minX": 0, "maxX": 18, "minY": 0, "maxY": 8},
                            }
                        )
                dump(r / "evidence/measured.json", {"result": {"components": elements}})
                dump(r / "evidence/metrics.json", {"items": metrics})
                dump(
                    r / "evidence/sheet.json",
                    {
                        "result": {
                            "sheet": {"bbox": {"minX": 0, "minY": 0, "maxX": 1170, "maxY": 825}},
                            "keepouts": [],
                        }
                    },
                )
                dump(r / "intent.json", {"zones": {"test": {"title": "偏置支路", "core": []}}})
                freeze(r, spec)
                p = generate(r)
                check = review(spec, p)
                self.assertEqual(check["errors"], [])
                self.assertEqual(check["marked"], 2)
                self.assertEqual(check["islands"], count + 2)
                self.assertEqual(len(check["labels"]), count)

    def test_flag_caption_catches_real_failure(self):
        root = ROOT / "auto-b"
        _, _, _, sizes, _ = inputs(root)
        p = read(root / "evidence/before-flags.json")
        with self.assertRaisesRegex(ValueError, "flag-caption-body"):
            lettering(p, sizes)

    def test_transfer_open_pins(self):
        base = ROOT / "auto-b"
        ir = read(base / "design.json")["connectivity"]
        d = read(base / "output/drawing.json")
        self.assertEqual(len(ir["connections"]), 114)
        screen = next(t for t in ir["components"] if t["id"] == "LCD1")
        opens = [p["number"] for p in screen["pins"] if p.get("connectionState") == "unconnected"]
        self.assertEqual(opens, ["1", "2", "9"])
        self.assertEqual(d["pinOwners"]["C9"], "LCD1.10")
        self.assertGreaterEqual(len(d["groups"]), 1)
        self.assertNotIn("LCD1.1", {p for group in d["groups"] for p in group})
        self.assertEqual(d["parts"]["LCD1"]["rotation"] % 90, 0)

    def test_ownership_cannot_cross_zones(self):
        with TemporaryDirectory() as temp:
            r = fixture(temp, "a")
            q = read(r / "intent.json")
            q["zones"]["env"]["owners"]["CO2_DECOUP"] = "MCU.2"
            dump(r / "intent.json", q)
            with self.assertRaisesRegex(ValueError, "owner roles"):
                inputs(r)

    def test_forbid_layout_and_unfit(self):
        with TemporaryDirectory() as temp:
            r = fixture(temp, "a")
            q = read(r / "intent.json")
            q["zones"]["main"]["rotation"] = 90
            dump(r / "intent.json", q)
            with self.assertRaises(ValueError):
                inputs(r)
        spec = {"intent": {"sheet": [0, 0, 500, 300], "keepouts": [[280, 0, 500, 100]]}}
        self.assertEqual(pack(spec, {"block": {"w": 500, "h": 150}}), [])
        for _, rows in pack(spec, {"unit": {"w": 210, "h": 120}}):
            self.assertFalse(intersects(rows["unit"], spec["intent"]["keepouts"][0]))


class Routing(unittest.TestCase):
    def test_off_grid_terminal_and_obstacle(self):
        lead = escape((11.5, 12.5), 0)
        self.assertEqual(lead[0], (11.5, 12.5))
        self.assertTrue(all(x % 5 == 0 for x in lead[-1]))
        obstacle = (30, 10, 70, 90)
        p = search((5, 50), [(95, 50)], [obstacle], [], [], "sig", (0, 0, 100, 100))
        self.assertGreaterEqual(len(p), 4)
        for a, b in itertools.pairwise(p):
            self.assertFalse(intersects(bounds(a, b), obstacle))

    def test_no_silent_jump(self):
        with self.assertRaises(ValueError):
            search((5, 50), [(95, 50)], [(30, 0, 70, 100)], [], [], "sig", (0, 0, 100, 100))

    def test_crossing_is_perpendicular(self):
        w = {"net": "pwr", "points": [(50, 0), (50, 100)], "label": False}
        result = search((10, 35), [(90, 35)], [], [w], [], "data", (0, 0, 100, 100))
        self.assertEqual(result, [(10, 35), (90, 35)])
        with self.assertRaises(ValueError):
            search((10, 35), [(90, 35)], [], [dict(w, label=True)], [], "data", (0, 0, 100, 100))


if __name__ == "__main__":
    unittest.main()
