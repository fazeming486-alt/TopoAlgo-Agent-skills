"""New fixtures must work after deleting all prior plans from their isolated inputs."""

import functools
import operator
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from audit import review, scene
from automatic import inputs
from identity import compare_pages, native_images, terminal_index
from live import dump, read
from staging import slots
from test_automatic import fixture, freeze, generate
from visual import evaluate

ROOT = Path(__file__).resolve().parents[3] / "project"
REF = ROOT / "_reference"


def reference(page):
    return read(REF / page / "list.json")["result"]


class Corpus(unittest.TestCase):
    def test_corpus(self):
        cases = read(REF / "cases.json")
        self.assertGreaterEqual(len(cases), 49)
        for c in cases:
            self.assertTrue(c["pins"] and c["segments"] and c["islandIndices"], c["title"])
            self.assertIn(c["rating"], ["推荐", "条件适用", "可改进"])
            self.assertTrue((REF / c["native"]["file"]).is_file())

    def test_instances(self):
        parent = reference("gan/top")
        child = reference("gan/stage")
        board = read(REF / "gan/board.enet")

        def run():
            return compare_pages({"top": parent}, board, child)

        r = run()
        self.assertFalse(r["errors"])
        self.assertEqual((r["counts"]["pins"], r["counts"]["physical"]), (828, 299))
        self.assertEqual(len(terminal_index(r)), 828)
        self.assertEqual(len(native_images(REF / "gan/top/native.bin")), 5)
        self.assertEqual(len({g["bindings"]["DIN"] for g in r["modules"].values()}), 4)
        self.assertTrue(all(len(g["parts"]) == 43 for g in r["modules"].values()))
        modified = next(c for c in board["components"].values() if c["props"].get("Group ID"))
        next(iter(modified["pinInfoMap"].values()))["net"] = "merged"
        self.assertIn("internal-net", [e[0] for e in run()["errors"]])

    def test_units(self):
        pages = {k: reference("hifi/" + k) for k in ("dac", "ab", "power", "interface", "io")}
        board = read(REF / "hifi/board.enet")
        r = compare_pages(pages, board)
        self.assertFalse(r["errors"])
        self.assertEqual(r["counts"]["units"], 337)
        self.assertEqual(len(terminal_index(r)), 1085)
        self.assertEqual(
            [len(i["pins"]) for i in r["instances"].values() if len(i["symbols"]) == 2], [8, 8]
        )
        self.assertEqual(set(functools.reduce(operator.iadd, r["shorts"][0]["sides"], [])), {"GND", "AGND"})
        for c in pages["ab"]["components"]:
            if c.get("designator") == "U30":
                c["uniqueId"] = "conflict"
                break
        self.assertIn("duplicate-reference", [e[0] for e in compare_pages(pages, board)["errors"]])

    def test_rails(self):
        groups = scene(reference("hifi/interface"))
        for count, net in [(7, "DVCC"), (4, "DVDD")]:
            (g,) = [g for g in groups if net in g["nets"] and any(p.startswith("U16.") for p in g["pins"])]
            self.assertEqual(len({p.split(".")[0] for p in g["pins"] if p.startswith("C")}), count)
            self.assertEqual(g["nets"], [net])

    def test_capacity(self):
        parts = [{"ref": str(i), "pins": list(range(2))} for i in range(136)]
        s = slots(parts, [0, 0, 1655, 1170], [[943, 10, 1645, 190]])
        self.assertEqual(len(set(s.values())), len(parts))
        self.assertRaises(ValueError, slots, parts, [0, 0, 200, 200], [])


class Composition(unittest.TestCase):
    def test_tampering(self):
        r = ROOT / "auto-c/right"
        s = read(r / "design.json")
        p = read(r / "output/drawing.json")
        it = read(r / "intent.json")
        self.assertFalse(evaluate(s, it, p)["errors"])
        # sever a feedback branch but leave its wire name present
        broken = deepcopy(p)
        broken["wires"] = [
            w for w in p["wires"] if not (w["net"] == "R-A" and w["zone"] == "positive" and not w["label"])
        ]
        self.assertIn("split-feedback", [q[0] for q in evaluate(s, it, broken)["errors"]])
        broken = deepcopy(p)
        broken["parts"]["C69"]["x"] += 10
        self.assertIn("channel-drift", [q[0] for q in evaluate(s, it, broken)["warnings"]])
        broken = deepcopy(p)
        broken["wires"] = [
            w
            for w in p["wires"]
            if not (
                w["zone"] == "bias" and w["net"] == "DAC_DVCC" and w["points"][0][1] == w["points"][1][1]
            )
        ]
        self.assertIn("split-rail", [q[0] for q in evaluate(s, it, broken)["errors"]])

    def test_intent_guard(self):
        with TemporaryDirectory() as tmp:
            r = fixture(tmp, "c/right")
            i = read(r / "intent.json")
            i["zones"]["positive"]["stages"][0]["x"] = "100"
            dump(r / "intent.json", i)
            self.assertRaises(ValueError, inputs, r)

    def test_isolated(self):
        for slug in ["c/right", "c/left", "c/single"]:
            with self.subTest(slug=slug), TemporaryDirectory() as tmp:
                r = fixture(tmp, slug)
                p = generate(r)
                actual = read(ROOT / ("auto-" + slug) / "output/drawing.json")
                for key in ["parts", "frames", "pins", "marks", "wires", "attrs"]:
                    self.assertEqual(actual[key], p[key], key)
                self.assertFalse(review(read(r / "design.json"), p)["errors"])

    def test_transfer_order(self):
        with TemporaryDirectory() as tmp:
            r = fixture(tmp, "c/right")
            s = read(r / "design.json")
            s["connectivity"]["components"].reverse()
            s["connectivity"]["connections"].reverse()
            freeze(r, s)
            p = generate(r)
            self.assertEqual(read(ROOT / "auto-c/right/output/drawing.json")["wires"], p["wires"])


if __name__ == "__main__":
    unittest.main()
