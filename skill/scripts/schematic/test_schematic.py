"""Offline regression suite. Uses live snapshots only as immutable fixtures."""

import copy
import unittest
from pathlib import Path

from audit import compact, islands, merge_local_ports, missing, review, scene
from execute import verify_zone
from layout import (
    Drawing,
    branch_families,
    functional_partition,
    place_branches,
    repeated_channel,
)
from live import read
from planner import channel_deviation, load_recipe

root = Path(__file__).resolve().parents[3]
trial = root / "project/trial"
spec = read(trial / "design.json")
measured = read(trial / "evidence/measured.json")["result"]
recipe = load_recipe(trial)
plan = compact(recipe.build(spec, measured))
final = read(trial / "evidence/1212-134428-894721/032-list.json")["result"]


def branch_sample(n, double=False, supply="VCC", offset=20):
    parts = []
    components = []
    links = []
    names = {supply, "GND"}
    roles = {}
    for j in range(n):
        mid = "enable_" + str(j)
        if double:
            names.add(mid)
        for kind, left, right in (
            [("R", supply, mid), ("C", mid, "GND")] if double else [("R", supply, "GND")]
        ):
            ref = kind + str(j + 1)
            roles[ref] = ref
            pins = [{"number": "1"}, {"number": "2"}]
            components.append({"id": ref, "ref": ref, "pins": pins})
            for p, net in zip(pins, [left, right]):
                links.append({"componentId": ref, "pinNumber": p["number"], "netId": net})
            symbol = copy.deepcopy(
                next(p for p in measured["components"] if p.get("designator") == kind + "1")
            )
            symbol["designator"] = ref
            for p in symbol["pins"]:
                p["x"] = symbol["x"] + (offset if p["pinNumber"] == "2" else -offset) * (-1 if j % 2 else 1)
                p["rotation"] = 0 if p["x"] > symbol["x"] else 180
            parts.append(symbol)
    cfg = {
        "connectivity": {
            "components": components,
            "connections": links,
            "nets": [{"id": k, "name": k} for k in names],
        },
        "intent": {
            "rails": [supply, "GND"],
            "signals": [],
            "roles": {"test": roles},
            "sheet": [0, 0, 1170, 825],
            "keepouts": [],
        },
    }
    d = Drawing(cfg, {"components": parts}, {"test": {"rect": [25, 25, 1145, 800], "title": "demo"}}).area(
        "test"
    )
    (family,) = branch_families(cfg, "test")
    taps = place_branches(d, family, 120, 450, 270)
    return cfg, compact(d.plan()), taps


class Generic(unittest.TestCase):
    def test_parallel_and_reversed(self):
        for n in [2, 4, 8]:
            cfg, p, _t = branch_sample(n, False, "P5V", 25)
            r = review(cfg, p)
            self.assertFalse(r["errors"])
            self.assertEqual((r["islands"], r["marked"]), (2, 2))

    def test_separate_midpoints(self):
        cfg, p, taps = branch_sample(3, True)
        r = review(cfg, p)
        self.assertFalse(r["errors"])
        self.assertEqual((r["islands"], r["marked"], len({n for n, _ in taps})), (5, 2, 3))
        p["wires"].append(
            {"net": taps[0][0], "zone": "test", "label": False, "points": [taps[0][1], taps[1][1]]}
        )
        self.assertIn("bridge-or-unknown", {a[0] for a in review(cfg, p)["errors"]})

    def test_independent_supply_pins(self):
        cfg, _p, _t = branch_sample(4)
        cfg["intent"]["pinOwners"] = {"R1": "A.1", "R2": "B.1", "R3": "A.1", "R4": "B.1"}
        groups = branch_families(cfg, "test")
        self.assertEqual([g["branches"] for g in groups], [[["R1"], ["R3"]], [["R2"], ["R4"]]])

    def test_direct_over_labels(self):
        p = {
            "parts": {},
            "pins": {"J1.1": [50, 100, 0], "J2.1": [170, 100, 180]},
            "marks": [],
            "exceptions": [],
            "frames": {"io": {"rect": [10, 10, 250, 200]}},
            "wires": [
                {"net": "DATA", "zone": "io", "points": [(50, 100), (90, 100)], "label": True},
                {"net": "DATA", "zone": "io", "points": [(170, 100), (130, 100)], "label": True},
            ],
        }
        result = merge_local_ports(p)
        self.assertEqual(sum(w["label"] for w in result["wires"]), 1)
        self.assertEqual(result["wires"][-1]["points"], [(90, 100), (130, 100)])
        p["parts"]["T1"] = {"bbox": [105, 90, 120, 110]}
        blocked = merge_local_ports(p)
        self.assertEqual(blocked["portDecisions"][0]["blocked"], "T1")
        self.assertEqual(sum(w["label"] for w in blocked["wires"]), 2)
        p["wires"][1]["zone"] = "other"
        self.assertFalse(merge_local_ports(p)["portDecisions"])

    def test_redundancy(self):
        cfg, p, _ = branch_sample(2)
        p["marks"].append(dict(p["marks"][0]))
        self.assertIn("redundant-marker", {e[0] for e in review(cfg, p)["errors"]})

    def test_t_not_x(self):
        h = ((0, 5), (10, 5))
        self.assertEqual(len(set(islands([h, ((5, 0), (5, 10))])[0])), 2)
        self.assertEqual(len(set(islands([h, ((5, 0), (5, 5))])[0])), 1)
        self.assertEqual(
            list(missing((5, 0), (5, 15), [((5, 5), (5, 10))])), [[[5, 0], [5, 5]], [[5, 10], [5, 15]]]
        )

    def test_packing(self):
        frames = functional_partition(
            [0, 0, 800, 500],
            [(200, [(2, "B", "b"), (1, "A", "a")]), (175, [(1, "C", "c")])],
            [[450, 0, 800, 195]],
        )
        self.assertLess(frames["c"]["rect"][2], 450)
        self.assertLess(frames["b"]["rect"][2], frames["a"]["rect"][0])


class Corpus(unittest.TestCase):
    def test_native_alias_and_matrix(self):
        d = read(root / "project/_reference/ch32/logic/list.json")["result"]
        g = next(
            g for g in read(root / "project/_reference/ch32/logic/islands.json") if "C1.2" in g["pins"]
        )
        self.assertEqual(g["nets"], ["1V8"])
        self.assertEqual(g["labels"][0][0], "VIO18")
        self.assertEqual(len(g["pins"]), 4)
        pos = repeated_channel(["RN3", "RN4", "RN9", "RN10"], (335, 1425), (135, 110), 2)
        self.assertEqual(
            pos, {c["designator"]: (c["x"], c["y"]) for c in d["components"] if c.get("designator") in pos}
        )

    def test_shunts(self):
        groups = read(root / "project/_reference/stm32/power/islands.json")
        for pin, net in [("R13.1", "VIN-"), ("R13.2", "GND"), ("R14.1", "GND"), ("R14.2", "VOUT-")]:
            self.assertEqual(next(g["nets"] for g in groups if pin in g["pins"]), [net])

    def test_false_cross_is_not_a_junction(self):
        d = read(trial / "evidence/wired.json")["result"]
        with self.assertRaises(ValueError):
            verify_zone(spec, plan, "buck", scene(d))
        codes = {e[0] for e in review(spec, plan, d)["errors"]}
        self.assertTrue({"partition", "split-required"} <= codes)

    def test_final(self):
        r = review(spec, plan, final)
        self.assertEqual(r["errors"], [])
        self.assertEqual((r["pins"], r["nc"], r["islands"]), (139, 29, 41))
        groups = scene(final)
        for z in plan["frames"]:
            verify_zone(spec, plan, z, groups)

    def test_reject_nc_and_moved_pin(self):
        data = copy.deepcopy(final)
        p = next(c for c in data["components"] if c.get("designator") == "U2")["pins"][0]
        p["x"] += 5
        p["noConnected"] = not p["noConnected"]
        self.assertTrue({"nc", "pin-moved"} <= {a[0] for a in review(spec, plan, data)["errors"]})

    def test_sensor_and_mcu_ownership(self):
        protected = plan["pinOwners"]
        self.assertEqual(protected, {"C7": "U2.2", "C8": "U2.2", "C9": "U3.7", "C10": "U4.3"})
        self.assertEqual(branch_families(spec, "env", protected), [])
        self.assertEqual(branch_families(spec, "main", protected)[0]["branches"], [["BULK"], ["DECOUP"]])

    def test_channel_consistency(self):
        bad = copy.deepcopy(plan)
        self.assertEqual(channel_deviation(bad), 0)
        bad["parts"]["R14"]["x"] += 5
        self.assertEqual(channel_deviation(bad), 1)
        bad["parts"]["R13"]["rotation"] += 180
        self.assertEqual(channel_deviation(bad), 2)

    def test_bad_spacing(self):
        bad = compact(recipe.build(spec, measured, pitch=80))
        check = review(spec, bad)
        self.assertIn("outside-zone", {e[0] for e in check["errors"]})
        region = next(d for d in check["locations"] if d["code"] == "outside-zone")
        self.assertEqual(region["parts"], ["C4"])
        self.assertIn("buck", region["zones"])
        self.assertEqual(region["bbox"], list(bad["parts"]["C4"]["bbox"]))

    def test_invalid_text(self):
        cfg, p, _ = branch_sample(2)
        bad = {
            "items": [
                {
                    "id": "d",
                    "designator": "R1",
                    "key": "Name",
                    "bbox": {"minX": 100, "minY": 350, "maxX": 140, "maxY": 370},
                }
            ]
        }
        self.assertIn("text-body", {e[0] for e in review(cfg, p, texts=bad)["errors"]})


if __name__ == "__main__":
    unittest.main()
