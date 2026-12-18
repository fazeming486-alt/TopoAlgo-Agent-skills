"""Physical package and unit tests using real measurement, reload and netlist evidence."""

import unittest
from copy import deepcopy
from tempfile import TemporaryDirectory

from audit import native_lines, review
from automatic import compare_snapshot, verification_inputs
from board import reconcile
from execute import moved_wire_delta
from identity import compare_pages
from live import read
from test_automatic import ROOT, fixture, generate
from unit_view import batches, index, native_view, symbol_view, text_view

I = ROOT / "auto-i/dual"


class Multipart(unittest.TestCase):
    def setUp(self):
        self.spec = read(I / "design.json")
        self.measured = read(I / "evidence/measured.json")["result"]

    def test_batch_and_partial_stage(self):
        spec = self.spec
        a, b, *others = spec["connectivity"]["components"]
        groups = list(batches(spec, [a, *others, b], set(), limit=3))
        self.assertEqual(groups[0], [a, b])
        with self.assertRaises(ValueError):
            list(batches(spec, [b, *others], {a["ref"]}))
        with self.assertRaises(ValueError):
            list(batches(spec, [a, b], set(), limit=1))
        self.assertEqual(index(spec)[1], {"U1": set("12345678")})
        spec["instances"][b["ref"]]["unit"] = spec["instances"][a["ref"]]["unit"]
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            index(spec)

    def test_ambiguous_or_changed_physical_id(self):
        for field, value in [("uniqueId", "other"), ("uniqueId", None), ("subPartName", "NE5532DR.1")]:
            data = deepcopy(self.measured)
            next(c for c in data["components"] if c.get("designator") == "U1")[field] = value
            with self.assertRaisesRegex(ValueError, "unresolved unit"):
                symbol_view(self.spec, data)
        rows = [c for c in self.measured["components"] if c.get("designator") == "U1"]
        rows[0]["pins"], rows[1]["pins"] = rows[1]["pins"], rows[0]["pins"]
        with self.assertRaisesRegex(ValueError, "unit terminal mismatch"):
            symbol_view(self.spec, self.measured)

    def test_rebuild_and_check(self):
        with TemporaryDirectory() as temp:
            root = fixture(temp, "i/dual")
            plan = generate(root)
        self.assertEqual(plan, read(I / "output/drawing.json"))
        for a, b in [("R2", "R4"), ("C1", "C2")]:
            self.assertEqual(plan["parts"][a]["y"], plan["parts"][b]["y"])
        report = read(I / "output/verify.json")
        raw, metrics = verification_inputs(I / report["source"])
        original = read(raw)["result"]
        view = symbol_view(self.spec, original)
        actual = text_view(self.spec, view, read(metrics)["result"])
        refs = {t["designator"] for t in actual["items"] if t.get("componentType") == "part"}
        self.assertTrue(set(self.spec["instances"]) <= refs)
        self.assertFalse(review(self.spec, plan, view, actual)["errors"])
        self.assertFalse(report["errors"])
        self.assertFalse(report["crossings"])
        netlist = read(I / "output/netlist.enet")
        comparison = compare_pages({"dual": native_view(view)}, netlist)
        self.assertFalse(comparison["errors"])
        self.assertEqual(comparison["counts"]["physical"], 8)
        self.assertEqual(comparison["counts"]["units"], 9)
        result = reconcile({"dual": self.spec}, netlist, {"dual": view})
        self.assertEqual(result, dict(parts=8, pins=22, nets=9, anonymous=4, errors=[]))
        self.assertTrue(not any(v for k, v in compare_snapshot(I, plan).items() if k != "source"))
        # A missing physical pad must fail both the native and frozen-target comparisons.
        op = next(c for c in netlist["components"].values() if c["props"]["Designator"] == "U1")
        op["pinInfoMap"].pop(next(iter(op["pinInfoMap"])))
        self.assertTrue(reconcile({"dual": self.spec}, netlist, {"dual": view})["errors"])
        self.assertTrue(compare_pages({"dual": original}, netlist)["errors"])

    def test_minimal_replacement(self):
        f = I / "first-pass"
        old, new = read(f / "drawing.json"), read(I / "output/drawing.json")
        raw, _ = verification_inputs(I / read(f / "verify.json")["source"])
        lines = native_lines(read(raw)["result"])
        chosen = moved_wire_delta(old, new, lines)
        self.assertEqual(len(chosen), 2)
        self.assertEqual({k for k in old["parts"] if old["parts"][k] != new["parts"][k]}, {"C2", "R4"})
        lines.append(((0, 0), (10, 0), "", next(iter(chosen))))
        self.assertIsNone(moved_wire_delta(old, new, lines))
