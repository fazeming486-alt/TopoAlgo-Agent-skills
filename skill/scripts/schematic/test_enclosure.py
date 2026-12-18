"""Native selection binding, independent rays, whole-sheet rejoining and fail-closed checks."""

import shutil
import sys
import unittest
from copy import deepcopy
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from atlas import reconcile
from audit import compact, review
from automatic import inputs, signature, verification_inputs
from enclosure import bind_profiles, check_transport, extract, lanes, placed
from layout import Drawing
from live import read
from stitch import prune_tails, solve
from test_automatic import ROOT, fixture, generate

TRIAL = ROOT / "auto-h/access"
OPA = ROOT / "auto-f/opa-offline"
REF = ROOT / "_reference/desktop/opa/list.json"
sys.path.insert(0, str(ROOT))
from join_f import blocks, source
from review_enclosures import inspect


def isolated(temp):
    root = fixture(temp, "h/access")
    for f in ("enclosures.svg", "enclosures-receipt.json", "artwork.json", "enclosures.json"):
        shutil.copyfile(TRIAL / "evidence" / f, root / "evidence" / f)
    return root


class NativeSelection(unittest.TestCase):
    def test_accumulating_selection(self):
        rows = {
            c["designator"]: c for c in read(REF)["result"]["components"] if c["componentType"] == "part"
        }
        folder = OPA / "symbols"
        keys = []
        for name in ["W1", "W2", "W3"]:
            keys.append(name)
            svg = (folder / (rows[name]["primitiveId"] + ".svg")).read_bytes()
            for key in keys:
                self.assertEqual(extract(svg, rows[key]), read(folder / (key + ".json")))
        self.assertEqual(read(folder / "W1.json"), read(folder / "W3.json"))
        stale = deepcopy(rows["W2"])
        stale["pins"][0]["x"] += 1
        with self.assertRaises(ValueError):
            extract(svg, stale)
        doc = ET.fromstring(svg)
        group = next(g for g in doc.iter() if g.get("c_partid") == "part")
        key = next(
            k
            for k in keys
            if any(el.get("id", "").startswith(rows[k]["primitiveId"] + "-") for el in group.iter())
        )
        ET.SubElement(group, "ellipse", id=rows[key]["primitiveId"] + "-unknown")
        with self.assertRaisesRegex(ValueError, "unsupported symbol"):
            extract(ET.tostring(doc), rows[key])

    def test_already_mirrored_measurement(self):
        from geometry import shape

        spec, _, measure, *_ = inputs(TRIAL)
        row = next(c for c in read(REF)["result"]["components"] if c.get("designator") == "W2")
        self.assertTrue(row["mirror"])
        row["enclosure"] = extract((OPA / "symbols/e61005.svg").read_bytes(), row)
        neutral = next(c for c in measure["components"] if c.get("designator") == "W2")
        for a in (0, 90, 180, 270):
            d = Drawing(spec, {"components": [row]}, {})
            d.variation = 0
            d.area("switched").put("W2", 0, 0, a)
            self.assertEqual(len(lanes(d)), 8)
            self.assertEqual(shape(row, a), shape(neutral, a))
            self.assertEqual(shape(row, a)[1], {k.split(".")[1]: tuple(v) for k, v in d.pins.items()})

    def test_mirror_and_rotation(self):
        spec, _, meas, *_ = inputs(TRIAL)
        for angle in (0, 90, 180, 270):
            for mirror in (True, False):
                d = Drawing(spec, meas, {})
                d.variation = 0
                d.area("switched").put("W2", 75, 110, angle, mirror)
                result = lanes(d)
                self.assertEqual(len(result), 8)
                for pin, (a, _) in result.items():
                    self.assertNotEqual((a - d.pins[pin][2]) % 360, 180)
                d.parts["W2"]["x"] += 1
                with self.assertRaises(ValueError):
                    lanes(d)

    def test_bad_art_and_mutated_plan(self):
        with TemporaryDirectory() as temp:
            root = isolated(temp)
            spec, _, meas, *_ = inputs(root)
            plan = read(TRIAL / "output/drawing.json")
            bind_profiles(root / "evidence", meas, plan)
            plan["parts"]["W1"]["enclosure"]["figures"].pop()
            with self.assertRaisesRegex(ValueError, "checksum"):
                placed(plan["parts"]["W1"])
            with self.assertRaisesRegex(ValueError, "unverified"):
                bind_profiles(root / "evidence", meas, plan)
            src = root / "evidence/enclosures.svg"
            src.write_bytes(src.read_bytes().replace(b"<svg ", b"<SVG ", 1))
            with self.assertRaisesRegex(ValueError, "manifest"):
                inputs(root)

    def test_reference_reverse_is_not_waived(self):
        m = read(REF)["result"]
        prof = {r: read(OPA / f"symbols/{r}.json") for r in ("W1", "W2", "W3")}
        findings = read(OPA / "symbols/opa-check.json")["result"]["findings"]
        report = inspect(m, prof, findings)
        self.assertEqual(report["blocked"], ["W3.2"])
        self.assertEqual(len(report["clearTerminals"]), 19)
        self.assertEqual(sum(not d["clear"] for d in report["decisions"]), 2)
        self.assertTrue(any(e[:2] == ["internal obstruction", "W3"] for e in report["problems"]))

    def test_no_cli_partial_write(self):
        d = read(TRIAL / "output/drawing.json")
        with self.assertRaisesRegex(ValueError, "sch_draw"):
            check_transport(d, None)
        check_transport(d, object())
        check_transport({"parts": {"U1": {"zone": "a"}}}, None)

    def test_cleanroom_and_native(self):
        with TemporaryDirectory() as temp:
            root = isolated(temp)
            plan = generate(root)
            self.assertEqual(plan, read(TRIAL / "output/drawing.json"))
            report = read(TRIAL / "output/verify.json")
            raw, metrics = verification_inputs(TRIAL / report["source"])
            data = read(raw)["result"]
            spec = read(root / "design.json")
            self.assertEqual(review(spec, plan, data, read(metrics)["result"])["errors"], [])
            self.assertFalse(report["check"]["passed"])
            self.assertTrue(read(TRIAL / "output/strict-drc.json")["passed"])
            self.assertEqual(report["board"], dict(pins=46, parts=16, nets=15, anonymous=6, errors=[]))
            c = next(c for c in data["components"] if c.get("designator") == "W2")
            c["device"]["uuid"] = "substitution"
            self.assertTrue(any(e[0] == "bad-enclosure" for e in review(spec, plan, data)["errors"]))

    def test_unrelated_wire_and_reversed_ray(self):
        spec = read(TRIAL / "design.json")
        p = read(TRIAL / "output/drawing.json")
        k = "W3"
        x, y, a = p["pins"][k + ".2"]
        self.assertEqual(a, 0)
        w = next(q for q in p["wires"] if [x, y] in q["points"])
        # An unrelated line crossing the frame must fail, even near an allowed lane.
        p["wires"].append(dict(w, points=[[x + 3, y - 70], [x + 3, y + 70]]))
        self.assertTrue(any(e[:2] == ["through-body", k] for e in review(spec, p)["errors"]))
        p["wires"].pop()
        w["points"] = [[x, y], [x - 80, y]]
        self.assertTrue(
            any(e[:2] == ["invalid-enclosure-exit", k + ".2"] for e in review(spec, p)["errors"])
        )


class JoinedPage(unittest.TestCase):
    def test_x_crossing_and_named_stub(self):
        def wire(n, a, b, label=False):
            return dict(net=n, zone="z", points=[a, b], label=label)

        p = dict(
            pins={"a": (0, 0), "b": (20, 0), "c": (10, -10), "d": (10, 10)},
            marks=[],
            wires=[
                wire("$1", (0, 0), (25, 0)),
                wire("SIG", (10, -10), (10, 10)),
                wire("SIG", (10, 10), (25, 10), True),
            ],
        )
        cleaned, removed = prune_tails(compact(p))
        self.assertEqual(len(removed), 1)
        self.assertEqual(cleaned["wires"][0]["points"], [(0, 0), (20, 0)])
        self.assertEqual(len(cleaned["wires"]), 3)
        self.assertFalse(prune_tails(cleaned)[1])
        p["wires"][1] = wire("SIG", (10, 0), (10, 10))
        with self.assertRaises(ValueError):
            prune_tails(compact(p))

    def test_rejoin_and_break(self):
        spec = source()["model"]
        zones = blocks(spec)
        folder = OPA / "ordered"
        records = read(folder / "local.json")
        report = read(folder / "report.json")
        spec["intent"].update(sheet=report["sheet"], keepouts=[])
        choices = {z: dict(rect=records[z]["rect"], plan=read(folder / (z + ".json"))) for z in zones}
        trial = report["trials"][report["winner"]]
        p, joins, checks = solve(spec, choices, trial["rects"], trial["variant"])
        self.assertFalse(checks["errors"])
        self.assertEqual(len(joins), 24)
        self.assertEqual(
            checks["projection"], dict(pins=254, connected=254, nets=73, anonymous=59, errors=[])
        )
        self.assertEqual(signature(p), signature(read(folder / "drawing.json")))
        self.assertLess(
            len(checks["crossings"]), len(read(OPA / "combined/report.json")["checks"]["crossings"])
        )
        self.assertFalse(prune_tails(p)[1])
        p["wires"] = [w for w in p["wires"] if w["net"] != joins[0]["net"]]
        with self.assertRaises(ValueError):
            reconcile(spec, {"page": p})
