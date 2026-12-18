"""Regression tests use fresh electrical data only, never stored placements."""

import itertools
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from agent_topology import describe
from catalogue import load
from circuit import Issue, compile_circuit
from design_intent import check_zone
from live import dump, read
from test_portable import invoke
from test_role_schematic import _gan_card_numeric


class AgentDecisions(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cards = load(self.root)
        self.source = self.root / "circuit.json"

    def compile(self, doc):
        return compile_circuit(doc, self.cards)

    def test_two_bridges_and_assembly_evidence(self):
        self.cards["GAN_NUM"] = _gan_card_numeric()
        parts = {}
        semantics = {}
        fet_roles = {
            "drain": ["1", "2", "3", "4", "10"],
            "source": ["5", "6", "9"],
            "sense-return": ["7"],
            "gate": ["8"],
        }
        for side, rail in (("1", "IN"), ("2", "OUT")):
            node = "mid" + side
            for name, d, s in (("QH", rail, node), ("QL", node, "COM")):
                k = name + side
                gate = "control" + k
                parts[k] = [
                    "GAN_NUM",
                    {str(i): d if i in (1, 2, 3, 4, 10) else gate if i == 8 else s for i in range(1, 11)},
                ]
                semantics[k] = {"category": "fet", "pinRoles": fet_roles}
                parts["P" + k] = ["C25804", gate, s]
            parts["BLEED" + side] = ["C25804", rail, "COM"]
            parts["CAP" + side] = ["C45783", rail, "COM"]
            parts["SENSE" + side] = ["C25804", "COM", "return" + side]
        parts.update(L1=["C167206", "mid1", "mid2"], L2=["C167206", "mid2", "mid1"])
        doc = {"rails": ["IN", "OUT", "COM"], "parts": parts, "semantics": semantics, "designIntent": {}}
        c = self.compile(doc)
        topo = c.analysis["topology"]
        self.assertEqual(len(topo["halfBridges"]), 2)
        self.assertEqual(topo["midpointLinks"][0]["links"], ["L1", "L2"])
        self.assertTrue(
            all(
                leg[key]["gateBranches"] == ["P" + leg[key]["part"]]
                for leg in topo["halfBridges"]
                for key in ("upper", "lower")
            )
        )
        self.assertEqual(
            {r["part"] for r in topo["returnCandidates"] if r["part"].startswith("SENSE")},
            {"SENSE1", "SENSE2"},
        )
        self.assertTrue(all(not row["fitOneOf"] for row in topo["parallel"]))
        doc["designIntent"]["fitOneOf"] = [["L1", "L2"]]
        topo = self.compile(doc).analysis["topology"]
        self.assertEqual([r["fitOneOf"] for r in topo["parallel"] if r["fitOneOf"]], [[["L1", "L2"]]])
        doc["designIntent"]["fitOneOf"] = [["L1", "CAP1"]]
        with self.assertRaises(Issue):
            self.compile(doc)

    def test_tap_splits_strict_chain(self):
        doc = {"rails": ["TOP", "REF"], "parts": {"X7": ["C25804", "TOP", "j"], "X5": ["C25804", "j", "REF"]}}
        c = self.compile(doc)
        self.assertEqual(describe(c.graph, c.zones)["series"][0]["junctions"], ["j"])
        doc["parts"]["X99"] = ["C45783", "j", "REF"]
        c = self.compile(doc)
        self.assertEqual(describe(c.graph, c.zones)["series"], [])

    def sample(self):
        a, b = ["C5", "C9"], ["C12", "C13"]
        return {
            "rails": ["VCC", "GND"],
            "parts": {k: ["C45783", "VCC", "GND"] for k in reversed(a + b)},
            "zones": {"input": a, "local": b},
            "designIntent": {
                "sheet": "main",
                "layout": {"row": ["input", "local"]},
                "zones": {
                    "input": {"bus": a, "draw": "bank", "vertical": a, "leftToRight": [a]},
                    "local": {"bus": b, "draw": "bank", "vertical": b, "leftToRight": [b]},
                },
            },
        }

    def test_reverse_decision_preserves_electricity(self):
        doc = self.sample()

        def run():
            dump(self.source, doc)
            invoke("analyze", self.root)
            evidence = read(self.root / "analysis.json")["topology"]
            self.assertEqual(len(evidence["parallel"]), 1)
            self.assertEqual(set(evidence["parallel"][0]["drawingGroups"]), {"input", "local"})
            result = invoke("solve", self.root)
            invoke("check", self.root, "--report")
            d = read(self.root / result["run"] / "output/drawing.json")
            report = read(self.root / "report/check.json")
            self.assertEqual(len(report["agentReview"]["local"]), 4)
            return d["parts"], report["electricalNets"]

        a, nets = run()
        self.assertLess(a["C5"]["x"], a["C9"]["x"])
        self.assertLess(a["C5"]["x"], a["C13"]["x"])
        doc["designIntent"]["layout"]["row"].reverse()
        doc["designIntent"]["zones"]["input"]["bus"].reverse()
        b, second = run()
        self.assertGreater(b["C5"]["x"], b["C9"]["x"])
        self.assertGreater(b["C5"]["x"], b["C13"]["x"])
        self.assertEqual(nets, second)

    def test_rejected_order_cannot_fall_back(self):
        doc = self.sample()
        doc["designIntent"]["zones"]["input"]["leftToRight"] = [["C9", "C5"]]
        dump(self.source, doc)
        failure = invoke("solve", self.root, code=2)
        self.assertIn("leftToRight", str(failure))

    def test_two_declared_buses_and_severed_copper(self):
        from design_intent import check_page

        doc = self.sample()
        doc["designIntent"].update(
            sections={"Input bank": ["input", "local"]}, links=[["C9.1", "C12.1"], ["C9.2", "C12.2"]]
        )
        dump(self.source, doc)
        result = invoke("solve", self.root)
        invoke("check", self.root, "--report")
        report = read(self.root / "report/check.json")
        self.assertEqual(len(report["agentReview"]["links"]), 2)
        self.assertEqual(len(report["physicalIslands"]), 2)
        p = read(self.root / result["run"] / "output/drawing.json")
        agent = self.compile(doc).spec["intent"]["agentLayout"]
        self.assertFalse(check_page(agent, p))
        self.assertFalse(any(f["outline"] for f in p["frames"].values()))
        p["wires"] = [w for w in p["wires"] if not (w.get("interzone") and w["net"] == "VCC")]
        self.assertIn(["broken-link", "C9.1", "C12.1", "VCC"], check_page(agent, p))

    def test_reject_bad_page_links(self):
        doc = self.sample()
        agent = doc["designIntent"]
        agent["sections"] = {"Input bank": ["input", "local"]}
        for links in (
            [["C9.1", "C12.2"]],
            [["C9.1", "C5.1"]],
            [["C9.2", "C12.2"]],
            [["C5.1", "C12.1"], ["C9.1", "C13.1"]],
            [["C9.1", "missing.1"]],
        ):
            with self.subTest(links=links), self.assertRaises(Issue):
                agent["links"] = links
                self.compile(doc)
        del agent["links"]
        for groups in (
            {"x": ["input"]},
            {"x": ["local", "input"]},
            {"x": ["input"], "y": ["input", "local"]},
        ):
            with self.subTest(groups=groups), self.assertRaises(Issue):
                agent["sections"] = groups
                self.compile(doc)

    def test_page_link_cannot_fall_back_to_two_names(self):
        doc = self.sample()
        doc["designIntent"].update(sections={"combined": ["input", "local"]}, links=[["C12.1", "C9.1"]])
        dump(self.source, doc)
        bad = invoke("solve", self.root, code=2)
        log = read(self.root / bad["problem"]["diagnostics"])
        self.assertIn("no clear adjacent path", str(log["candidates"]))

    def test_paired_signal_lanes_avoid_obstacles(self):
        from page_links import check_links, connect

        agent = {"sections": {"signals": ["a", "b"]}, "links": []}
        p = {
            "frames": {"a": {"rect": [0, 0, 160, 160]}, "b": {"rect": [180, 0, 340, 160]}},
            "wires": [],
            "marks": [],
            "parts": {},
            "pins": {},
        }
        for i, n in enumerate(("SIG", "CLK")):
            keys = ["A." + str(i), "B." + str(i)]
            agent["links"].append(
                {"net": n, "pins": keys, "zones": ["a", "b"], "power": False, "returnBus": False}
            )
            for key, z, x, ex, y in zip(keys, "ab", (10, 330), (90, 250), (110 - i * 15, 50 - i * 15)):
                p["pins"][key] = [x, y, 0]
                p["wires"].append({"net": n, "zone": z, "points": [[x, y], [ex, y]], "label": True})
        from copy import deepcopy

        blocked = deepcopy(p)
        blocked["parts"] = {"wall": {"bbox": [100, 0, 140, 130]}}
        with self.assertRaises(ValueError):
            connect(agent, blocked)
        connect(agent, p)
        self.assertFalse(check_links(agent, p))
        self.assertEqual(sum(w["label"] for w in p["wires"]), 2)
        lanes = [w["points"][0][0] for w in p["wires"] if w["points"][0][0] == w["points"][1][0]]
        self.assertGreaterEqual(lanes[0] - lanes[1], 10)

    def test_spread_respects_pin_order(self):
        from agent_layout import fan_offsets

        ys = [60, *range(0, -140, -10), -170]
        levels = [y + s for y, s in zip(ys, fan_offsets(ys))]
        self.assertEqual((levels[0], levels[-1]), (60, -170))
        self.assertTrue(all(a - b >= 15 for a, b in itertools.pairwise(levels)))

    def test_compact_label_rows_stay_straight_even_with_legacy_spread(self):
        from unittest.mock import Mock

        from agent_layout import fan

        pins = {f"chip.{i}": (10, -10 * i) for i in range(8)}
        d = Mock(core="chip", pinmap={"chip": list(pins)})
        d.spec = {"intent": {"rails": [], "returns": [], "agentLayout": {"compact": True}}}
        d.pos.side_effect = pins.__getitem__
        d.net.side_effect = lambda p: "data_" + p
        d.direction.return_value = 0
        fan(d, {"spread": True})
        d.path.assert_not_called()
        self.assertEqual([call.args[0] for call in d.port.call_args_list], list(pins))

    def test_spread_only_conflicting_components(self):
        from agent_layout import component_rows

        boxes = [(14, 15)] * 3
        self.assertEqual(component_rows([125, 80, 25], boxes), [125, 80, 25])
        placed = component_rows([125, 115, 25], boxes)
        self.assertEqual(placed[-1], 25)
        self.assertEqual(placed[0] - placed[1], 35)
        self.assertEqual(component_rows([10, 0], [(3, 2), (3, 2)]), [10, 0])
        self.assertEqual(component_rows([-65], [(10, 10)]), [-65])

    def test_compact_offsets_align_both_ends_of_a_chain(self):
        from page_links import align_signals

        levels = [("a", "b", 15), ("a", "b", 15), ("b", "c", -10), ("b", "d", 5)]
        ranges = {"a": [0], "b": range(-20, 25, 5), "c": range(-10, 15, 5), "d": [20]}
        self.assertEqual(align_signals(levels, ranges), {"a": 0, "b": 15, "c": 5, "d": 20})
        self.assertIsNone(align_signals(levels + [("d", "a", 10)], ranges))

    def test_compact_preserves_taps_and_unrelated_names(self):
        from page_links import trim_inputs

        agent = {"links": [{"zones": ["left", "right"], "net": "data", "power": False}]}
        wires = [
            {"net": "data", "points": [(200, 30), (45, 30)], "label": True},
            {"net": "data", "points": [(155, 30), (155, 45)], "label": False},
            {"net": "other", "points": [(200, 10), (70, 10)], "label": True},
        ]
        p = {"marks": [], "parts": {}, "pins": {"pin": [200, 30, 180]}, "wires": wires}
        rect = trim_inputs(agent, "right", p, [40, 0, 225, 50])
        self.assertEqual(wires[0]["points"][-1], (140, 30))
        self.assertTrue(wires[2]["label"])
        self.assertLess(rect[0], 70)
        self.assertGreater(rect[0], 40)

    def test_compact_bank_pair_replays_real_conductors(self):
        doc = self.sample()
        doc["designIntent"].update(
            compact=True,
            sections={"stages": ["input", "local"]},
            links=[["C9.1", "C12.1"], ["C9.2", "C12.2"]],
        )
        dump(self.source, doc)
        result = invoke("solve", self.root)
        invoke("check", self.root, "--report")
        p = read(self.root / result["run"] / "output/drawing.json")
        self.assertEqual(len([w for w in p["wires"] if w.get("interzone")]), 2)
        self.assertEqual(len(read(self.root / "report/check.json")["physicalIslands"]), 2)
        doc["designIntent"]["compact"] = "yes"
        with self.assertRaises(Issue):
            self.compile(doc)

    def test_no_missing_or_repeated_zones(self):
        doc = self.sample()
        doc["designIntent"]["layout"]["row"] = ["local", "local"]
        with self.assertRaises(Issue):
            self.compile(doc)

    def test_reject_wrong_tap_and_wrong_anchor(self):
        doc = self.sample()
        row = doc["designIntent"]["zones"]["input"]
        for key, v in (
            ("anchors", ["X.1"]),
            ("addLocal", [["C5.1", "C9.2"]]),
            ("inline", [["C12.2", "C5.1", "C5.2", "C13.1"]]),
            ("x", 50),
        ):
            row[key] = v
            with self.assertRaises(Issue):
                self.compile(doc)
            del row[key]

    def test_same_net_tee_obscures_name(self):
        plan = {
            "parts": {},
            "wires": [
                {"label": True, "net": "node", "zone": "A", "points": [[0, 0], [80, 0]]},
                {"label": False, "net": "node", "zone": "A", "points": [[50, 0], [50, 30]]},
            ],
        }
        self.assertEqual(check_zone({"draw": "fan"}, plan)[0][0], "name-on-branch")
        plan["wires"][1]["points"] = [[20, 0], [20, 30]]
        self.assertEqual(check_zone({"draw": "fan"}, plan), [])
