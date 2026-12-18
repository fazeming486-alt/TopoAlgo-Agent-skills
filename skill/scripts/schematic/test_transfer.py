"""No editor, source drawing or previous coordinates supplied to cold solvers."""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from xml.etree import ElementTree

from atlas import reconcile
from audit import compact, edges, islands, review
from automatic import local_candidates, signature
from geometry import normalize
from inverting import detect
from live import dump, read
from test_automatic import fixture, generate
from transfer import group, study

project = Path(__file__).resolve().parents[3] / "project"
base = project / "auto-g"
work = base / "composed"
opa = project / "auto-f/opa-offline"


def drawings():
    return {k.stem: read(k) for k in (work / "sheets").glob("page-*.json")}


class Transfer(TestCase):
    def test_reject_hidden_layout_and_unknown_state(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for tag, pattern in [
                ("point", "normalized symbol"),
                ("wires", "layout field"),
                ("open", "terminal"),
                ("text", "text position"),
                ("supply", "common return"),
                ("identity", "unresolved unit"),
            ]:
                m = read(work / "terminal-model.json")
                intent = m["model"]["intent"]
                if tag == "point":
                    m["symbols"]["components"][0]["x"] = 345
                if tag == "wires":
                    intent["wires"] = []
                if tag == "open":
                    next(
                        p
                        for c in m["model"]["connectivity"]["components"]
                        for p in c["pins"]
                        if p.get("connectionState") == "unconnected"
                    ).pop("connectionState")
                if tag == "text":
                    m["sizes"]["items"][0]["bbox"]["minX"] = 5
                if tag == "supply":
                    intent["rails"].reverse()
                if tag == "identity":
                    next(iter(m["instances"].values()))["unit"] = ""
                dump(folder / "terminal-model.json", m)
                with self.subTest(tag=tag), self.assertRaisesRegex(ValueError, pattern):
                    study(folder)

    def test_first_run_immutable(self):
        root = base / "first"
        v = read(root / "first-run.json")
        self.assertEqual(v["allowed"], ["terminal-model.json"])
        for target, digest in [
            (project / "auto-f/evidence/engine-v4.zip", v["engine"]),
            (base / "evidence/terminal-model.json", v["input"]),
        ] + [(root / k, s) for k, s in v["artifacts"].items()]:
            self.assertEqual(sha256(target.read_bytes()).hexdigest(), digest, target)
        report = read(root / "local-study.json")
        self.assertEqual((report["solved"], report["total"], report["covered"]), (50, 57, 82))

    def test_witnessed_joint_and_unconnected_crossing(self):
        def draw(runs):
            return compact(
                dict(wires=[dict(zone="z", net="n", points=points, label=False) for points in runs])
            )

        x = ((-5, 0), (5, 0))
        y = ((0, -5), (0, 5))
        for runs, count in [
            ([x, y], 2),
            ([(x[0], (0, 0)), ((0, 0), x[1]), y], 1),
            ([x, (y[0], (0, 0)), ((0, 0), y[1])], 1),
        ]:
            result = draw(runs)
            self.assertEqual(len(set(islands(edges(result))[0])), count)
            self.assertEqual(compact(result), result)

    def test_guards_on_boundaries(self):
        spec = read(work / "terminal-model.json")["model"]
        target = spec["intent"]
        target["signals"].append("$N29")
        target["interfaces"].append("$N29")
        with self.assertRaisesRegex(ValueError, "explicit named"):
            group(spec)
        target["interfaces"].pop()
        target["associations"].append(target["associations"][0])
        with self.assertRaisesRegex(ValueError, "ambiguous functional"):
            group(spec)

    def test_measured_pin_order_and_shared_returns(self):
        m = read(work / "terminal-model.json")
        report = read(work / "local-study.json")
        self.assertEqual(signature(m), report["digest"])
        s = m["model"]
        self.assertEqual(group(s), [q["members"] for q in report["modules"]])
        sizes, shapes = normalize(m["symbols"], m["sizes"])
        for part in ["FPC2", "U8", "C10", "C1", "U2"]:
            r = next(q for q in report["modules"] if part in q["members"])
            z = r["zone"]
            s["intent"]["roles"][z] = {k: k for k in r["members"]}
            log = []
            selected = r.get("selectedPolicy", "intent")
            opts = local_candidates(s, m["symbols"], sizes, shapes, z, r[selected], log)
            self.assertTrue(opts, log)
            plan = opts[0]["plan"]
            if part == "U2":
                self.assertEqual(selected, "fan")
                self.assertLess(
                    opts[0]["score"][3],
                    min(q["score"][3] for q in r["bundleAttempts"] if q.get("errors") == []),
                )
            if part in ("C10", "C1"):
                self.assertEqual(selected, "bank")
                self.assertEqual(len({c["y"] for c in plan["parts"].values()}), 1)
                self.assertEqual(len([t for t in plan["marks"] if t["kind"] == "ground"]), 1)
            if part == "FPC2":
                self.assertIn(["FPC2.5", "FPC2.6", "FPC2.7"], plan["groups"])

    def test_cross_sheet_partition(self):
        d = drawings()
        self.assertEqual(len(d), 5)
        s = read(work / "terminal-model.json")["model"]
        report = reconcile(s, d)
        self.assertEqual(report, dict(pins=444, connected=424, nets=105, anonymous=27, errors=[]))
        self.assertEqual(report, read(work / "sheets/report.json")["projection"])
        for sheet, p in d.items():
            ElementTree.parse(work / "sheets" / (sheet + ".svg"))
            from copy import deepcopy

            a = deepcopy(s)
            a["intent"].update(sheet=[0, 0, 1650, 1170], keepouts=[[0, 0, 1650, 85]])
            c = a["connectivity"]
            c["components"] = [q for q in c["components"] if q["id"] in p["parts"]]
            c["connections"] = [q for q in c["connections"] if q["componentId"] in p["parts"]]
            self.assertEqual(review(a, p, texts=dict(items=p["predicted"]))["errors"], [])

    def test_cross_domain_short(self):
        d = drawings()
        s = read(work / "terminal-model.json")["model"]
        t = next(t for p in d.values() for t in p["marks"] if t["net"] == "AGND")
        t["net"] = "GND1"
        with self.assertRaisesRegex(ValueError, "partitions|network name"):
            reconcile(s, d)

    def test_missing_named_exit(self):
        d = drawings()
        s = read(work / "terminal-model.json")["model"]
        t = next(t for p in d.values() for t in p["wires"] if t["label"] and t["net"].startswith("DVP_"))
        t["label"] = False
        with self.assertRaisesRegex(ValueError, "partitions|network name"):
            reconcile(s, d)

    def test_feedback_units(self):
        m = read(opa / "terminal-model.json")
        sizes, shapes = normalize(m["symbols"], m["sizes"])
        spec = m["model"]
        cells = read(opa / "cascades/report.json")["cells"]
        self.assertEqual(
            detect(spec),
            sorted(
                [loop for c in cells.values() for loop in c["policy"]["loops"]], key=lambda q: q["output"]
            ),
        )
        self.assertEqual(len(detect(spec)), 8)
        for z, c in cells.items():
            pol = c["policy"]
            spec["intent"]["roles"][z] = {k: k for stage in pol["stages"] for k in stage["members"]}
            log = []
            options = local_candidates(spec, m["symbols"], sizes, shapes, z, pol, log)
            self.assertTrue(options, log)
            self.assertTrue(c["unjoined"])
            self.assertFalse(
                any(w["label"] and w["net"].startswith("$") for w in options[0]["plan"]["wires"])
            )
            pol["loops"][0]["parallel"][0] = pol["stages"][0]["inputs"][0]
            self.assertFalse(local_candidates(spec, m["symbols"], sizes, shapes, z, pol, []))

    def test_engine_replay(self):
        for slug in ["e/left", "e/right", "f/pa"]:
            with self.subTest(slug=slug), TemporaryDirectory() as tmp:
                result = generate(fixture(tmp, slug))
                old = read(project / f"auto-{slug}/output/drawing.json")
                for p in [result, old]:
                    for k in ["wires", "groups"]:
                        p[k].sort(key=signature)
                self.assertEqual(signature(old), signature(result))
                self.assertFalse(read(project / f"auto-{slug}/output/verify.json")["errors"])
                self.assertFalse(read(project / f"auto-{slug}/output/strict-drc.json")["passed"])
