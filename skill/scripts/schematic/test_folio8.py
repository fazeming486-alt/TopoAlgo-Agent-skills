"""Board invariants independent of private reference workspace data."""

import contextlib
import io
import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from allocation8 import Board
from board import package_index
from catalogue import load, snapshot
from circuit import Issue
from evidence8 import ingest
from folio import example, inventory, verified
from live import dump, read
from offline import main
from packing8 import plan
from proof8 import contacts


class FolioTests(unittest.TestCase):
    def setUp(self):
        t = TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name) / "有空格 目录"
        self.cards = load()

    def cli(self, *args, code=0):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            result = main(list(map(str, args)))
        self.assertEqual(result, code, buf.getvalue())
        return json.loads(buf.getvalue())

    def test_disk_recovery(self):
        self.cli("new", self.root, "--board")
        first = self.cli("solve", self.root)
        with patch("offline.run_dir", side_effect=PermissionError(13, "permission denied", "runs")):
            error = self.cli("solve", self.root, code=2)
        self.assertEqual(error["problem"]["code"], "WORKSPACE_IO")
        self.assertEqual(first["run"], read(self.root / "last-success.json")["run"])
        self.assertEqual(len(list((self.root / "failures").glob("*.json"))), 1)
        self.assertEqual(self.cli("check", self.root, code=2)["problem"]["code"], "STALE")
        self.assertEqual(self.cli("solve", self.root)["status"], "offline_pass")

    def test_partial_stale(self):
        self.cli("new", self.root, "--board")
        x = self.cli("solve", self.root, "--pages", "ctrl")
        self.assertEqual(x["status"], "partial_pass")
        self.cli("check", self.root, "--report")
        self.assertEqual(read(self.root / "report/check.json")["boundary"]["EN"], ["C1.1"])
        f = self.root / x["run"] / "ctrl/drawing.json"
        f.write_text("{}", encoding="utf8")
        with self.assertRaises(Issue):
            verified(self.root)

    def test_same_supplier_distinct_uuid(self):
        self.root.mkdir()
        card = deepcopy(self.cards["C25804"])
        card["deviceUuid"] = "other-evidence"
        src = self.root.parent / "measurements.json"
        dump(src, snapshot({"C25804": card}))
        info = ingest(self.root, src)
        self.assertEqual(len(info["conflicts"]["C25804"]), 2)
        self.assertEqual(load(self.root)["C25804"], self.cards["C25804"])

    def test_nc_value_not_pin_state(self):
        doc = example()
        self.cards["C25804"]["value"] = "NC"
        b = Board(doc, self.cards)
        self.assertEqual(b.analysis()["counts"]["nc"], 0)
        rr = inventory(b, {z: plan(b, z)[0] for z in b.pages})
        self.assertEqual(rr["crossPageLinks"], {"EN": ["ctrl", "port"]})
        self.assertEqual(rr["inventory"]["connected"], 4)

    def test_real_cross_page_identity(self):
        def spec(n):
            k = "unit" + str(n)
            return dict(
                instances={k: dict(physical="U5", unit="pkg." + str(n))},
                connectivity=dict(
                    components=[
                        dict(
                            ref=k,
                            device=dict(libraryUuid="lib", deviceUuid="device"),
                            footprint="foot",
                            pins=[dict(number=str(n))],
                        )
                    ]
                ),
            )

        a, b = spec(1), spec(2)
        self.assertEqual(package_index([a, b]), {"U5": {"1", "2"}})
        with self.assertRaises(ValueError):
            package_index([a, a])
        b["connectivity"]["components"][0]["pins"][0]["number"] = "1"
        with self.assertRaises(ValueError):
            package_index([a, b])

    def test_subgrid_translation(self):
        from dense8 import Tile, empty
        from packing8 import append

        b = Board(example(), self.cards)
        t = Tile(b, "ctrl")
        t.put("R1")
        t.wire("VCC", (-20, 0), (-40, 0))
        t.mark("VCC", -40, 0)
        a, d = empty(), empty()
        append(a, t.d, 0, 930.49995)
        append(d, a, 0, -192)
        self.assertEqual(d["pins"]["R1.1"][1], 738.49995)
        self.assertEqual(d["marks"][0]["y"], 738.49995)
        self.assertEqual(d["wires"][0]["points"][0][1], 738.49995)

    def test_same_side_pair(self):
        from dense8 import inline_pair

        u = self.cards["C25804"]["units"][0]
        for y, pin in zip([5, -5], u["pins"]):
            pin.update(x=-20, y=y, rotation=180)
        b = Board(example(), self.cards)
        self.assertFalse(inline_pair(b, "R1"))
        self.assertTrue(plan(b, "ctrl")[0])

    def test_vertical_owner_and_tall_labels(self):
        doc = dict(
            title="Vertical",
            rails=["VCC", "VEE", "GND"],
            parts={
                "U1": ["C7426", dict(zip("12345678", ["A", "B", "C", "VEE", "D", "E", "F", "VCC"]))],
                "C1": ["C30926", "VCC", "GND"],
                "C2": ["C30926", "VCC", "GND"],
                "C3": ["C30926", "VEE", "GND"],
            },
            owners={"C1": "U1.8", "C2": "U1.8", "C3": "U1.4"},
            pages=[dict(id="A", title="stage", cores=["U1@1", "U1@2"])],
        )
        card = self.cards["C30926"]
        card["value"] = "4.7uF/16V"
        card["units"][0]["bbox"].update(minY=-8.5, maxY=8.5)
        b = Board(doc, self.cards)
        d, history = plan(b, "A")
        self.assertIsNotNone(d, history["attempts"][-1])
        rows = inventory(b, {"A": d})["pinComparison"]
        for k, p in doc["owners"].items():
            self.assertEqual(rows[k + ".1"]["island"], rows[p]["island"])

    def test_page_reflow(self):
        d = example()
        card = self.cards["C25804"]
        u = card["units"][0]
        u["bbox"].update(minY=-390, maxY=390)
        u["pins"] = [
            dict(
                pinNumber=str(i + 1),
                pinName=str(i + 1),
                x=side * 40,
                y=0,
                rotation=180 if side == -1 else 0,
            )
            for i, side in enumerate((-1, 1))
        ]
        b = Board(d, self.cards)
        self.assertEqual(plan(b, "ctrl")[0]["paper"], "A3")
        self.assertEqual(plan(b, "port")[0]["paper"], "A4")
        d["paper"] = "A4"
        self.assertIsNone(plan(Board(d, self.cards), "ctrl")[0])

    def test_islands_from_edges(self):
        d = dict(
            pins={"A.1": [0, 0, 0], "A.2": [20, 0, 0], "A.3": [10, -10, 0], "A.4": [10, 10, 0]},
            marks=[],
            wires=[
                dict(net="false", points=a, zone="z") for a in [[[0, 0], [20, 0]], [[10, -10], [10, 10]]]
            ],
            groups=[["A.1", "A.2"], ["A.1", "A.2"]],
        )
        e = dict(zip(d["pins"], ["$A", "$A", "$B", "$B"]))
        p = contacts({"X": d}, e)
        self.assertEqual((len(p["physicalIslands"]), len(p["crossings"])), (2, 1))
        d["wires"][0]["points"].insert(1, [10, 0])
        with self.assertRaises(ValueError):
            contacts({"X": d}, e)

    def test_invalid_inputs(self):
        d = example()
        d["pages"][1]["id"] = "CTRL"
        with self.assertRaises(Issue):
            Board(d, self.cards)
        d = example()
        d["owners"] = {"C1": "R1.1"}
        with self.assertRaises(Issue):
            Board(d, self.cards)
        d = example()
        d["parts"]["R1"][2] = d["parts"]["C1"][1] = "$A"
        with self.assertRaises(Issue):
            Board(d, self.cards)

    def test_unit_count_and_permission(self):
        self.cli("new", self.root, "--board")
        doc = example()
        doc["parts"]["C1"][0] = "C00000"
        dump(self.root / "circuit.json", doc)
        self.cli("analyze", self.root, code=2)
        self.assertEqual(read(self.root / "missing.json")["need"], ["C00000"])

    def test_multipage_folio_with_per_page_zones_and_crosspage_ports(self):
        """Multi-page folio with per-page zones routes each page via plan_auto and preserves proof8 cross-page links."""
        self.root.mkdir(parents=True, exist_ok=True)
        ldo = {
            "code": "T_LDO_MP",
            "model": "LDO_MP_TEST",
            "footprint": "SOT-223",
            "value": "LDO-3.3V",
            "kind": "IC",
            "classification": ["电源管理", "线性稳压器(LDO)"],
            "description": "Generic fixed 3.3V LDO",
            "deviceUuid": "dev-ldo-mp",
            "libraryUuid": "lib-mp",
            "units": [
                {
                    "unit": "LDO_MP_TEST.1",
                    "bbox": {"minX": -30.0, "minY": -25.0, "maxX": 30.0, "maxY": 25.0},
                    "nameSize": [30, 10],
                    "pins": [
                        {"pinNumber": "1", "pinName": "GND", "x": 0, "y": -35, "rotation": 270},
                        {"pinNumber": "2", "pinName": "VOUT", "x": 40, "y": 10, "rotation": 0},
                        {"pinNumber": "3", "pinName": "VIN", "x": -40, "y": 0, "rotation": 180},
                        {"pinNumber": "4", "pinName": "VOUT", "x": 40, "y": -10, "rotation": 0},
                    ],
                }
            ],
        }
        op = {
            "code": "T_OPA_MP",
            "model": "OPA_MP_TEST",
            "footprint": "SOT-23-5",
            "value": "OPA_MP",
            "kind": "IC",
            "classification": ["放大器", "运算放大器"],
            "description": "Generic single op-amp with bare +/- pins",
            "deviceUuid": "dev-opa-mp",
            "libraryUuid": "lib-mp",
            "units": [
                {
                    "unit": "OPA_MP_TEST.1",
                    "bbox": {"minX": -20.0, "minY": -25.0, "maxX": 20.0, "maxY": 25.0},
                    "nameSize": [30, 10],
                    "pins": [
                        {"pinNumber": "1", "pinName": "+", "x": -30, "y": 10, "rotation": 180},
                        {"pinNumber": "2", "pinName": "V-", "x": 0, "y": -35, "rotation": 270},
                        {"pinNumber": "3", "pinName": "-", "x": -30, "y": -10, "rotation": 180},
                        {"pinNumber": "4", "pinName": "OUT", "x": 30, "y": 0, "rotation": 0},
                        {"pinNumber": "5", "pinName": "V+", "x": 0, "y": 35, "rotation": 90},
                    ],
                }
            ],
        }
        conn = {
            "code": "T_HDR_MP",
            "model": "HDR_MP_TEST",
            "footprint": "HDR-1X3",
            "value": "HDR-3P",
            "kind": "J",
            "classification": ["连接器", "排针"],
            "description": "Generic 3-pin header",
            "deviceUuid": "dev-hdr-mp",
            "libraryUuid": "lib-mp",
            "units": [
                {
                    "unit": "HDR_MP_TEST.1",
                    "bbox": {"minX": -20.0, "minY": -25.0, "maxX": 20.0, "maxY": 25.0},
                    "nameSize": [30, 10],
                    "pins": [
                        {"pinNumber": "1", "pinName": "1", "x": 30, "y": 10, "rotation": 0},
                        {"pinNumber": "2", "pinName": "2", "x": 30, "y": 0, "rotation": 0},
                        {"pinNumber": "3", "pinName": "3", "x": 30, "y": -10, "rotation": 0},
                    ],
                }
            ],
        }
        cards = deepcopy(self.cards)
        cards.update({ldo["code"]: ldo, op["code"]: op, conn["code"]: conn})
        dump(self.root / "parts.json", snapshot(cards))
        doc = {
            "title": "MultiPageZonesRegression",
            "paper": "A4",
            "rails": ["5V_IN", "3V3", "GND"],
            "returns": ["GND"],
            "parts": {
                "U1": ["T_LDO_MP", {"1": "GND", "2": "3V3", "3": "5V_IN", "4": "3V3"}],
                "C1": ["C30926", "5V_IN", "GND"],
                "C2": ["C30926", "3V3", "GND"],
                "J1": ["T_HDR_MP", {"1": "5V_IN", "2": "GND", "3": "SIG_IN"}],
                "U2": ["T_OPA_MP", {"1": "SIG_IN", "2": "GND", "3": "$FB", "4": "SIG_OUT", "5": "3V3"}],
                "R1": ["C25804", "SIG_OUT", "$FB"],
                "R2": ["C25804", "$FB", "GND"],
                "C3": ["C30926", "3V3", "GND"],
            },
            "pages": [
                {
                    "id": "P_PWR",
                    "title": "PowerAndInput",
                    "zones": {
                        "电源稳压": ["U1", "C1", "C2"],
                        "输入端子": ["J1"],
                    },
                    "crossPage": {"SIG_IN": "out"},
                },
                {
                    "id": "P_AFE",
                    "title": "AnalogFrontEnd",
                    "zones": {
                        "运放前端": ["U2", "R1", "R2", "C3"],
                    },
                    "crossPage": {"SIG_IN": "in", "SIG_OUT": "out"},
                },
            ],
        }
        dump(self.root / "circuit.json", doc)
        res = self.cli("solve", self.root)
        self.assertEqual(res["status"], "offline_pass", res)
        self.assertEqual(res["inventory"]["crossings"], 0, res)
        self.cli("check", self.root, "--report")
        chk = read(self.root / "report/check.json")
        self.assertEqual(chk["crossPageLinks"].get("SIG_IN"), ["P_AFE", "P_PWR"])
        self.assertEqual(res["pages"]["P_PWR"]["algorithms"], {"电源稳压": "power_ldo", "输入端子": "fanout_ic"})
        self.assertEqual(res["pages"]["P_AFE"]["algorithms"], {"运放前端": "analog_chain"})
        d_pwr = read(self.root / res["run"] / "P_PWR/drawing.json")
        d_afe = read(self.root / res["run"] / "P_AFE/drawing.json")
        self.assertTrue(any(w.get("net") == "SIG_IN" for w in d_pwr["wires"]))
        afe_ports = {m["net"]: m["kind"] for m in d_afe["marks"] if m["kind"].startswith("net_port")}
        self.assertEqual(afe_ports.get("SIG_IN"), "net_port_in")
        self.assertEqual(afe_ports.get("SIG_OUT"), "net_port_out")

    def test_multipage_split_multiunit_ic_zones_and_proof8(self):
        """3-unit split IC across pages and same-page zones routes via fanout_ic with 0 crossings."""
        self.root.mkdir(parents=True, exist_ok=True)
        multi3 = {
            "code": "T_MULTI3",
            "model": "SOC_3UNIT_TEST",
            "footprint": "QFN-32",
            "value": "SOC-3U",
            "kind": "IC",
            "classification": ["微控制器"],
            "description": "Generic 3-unit split SoC",
            "deviceUuid": "dev-multi3",
            "libraryUuid": "lib-mp",
            "units": [
                {
                    "unit": "SOC_3UNIT_TEST.1",
                    "bbox": {"minX": -40.0, "minY": -35.0, "maxX": 40.0, "maxY": 35.0},
                    "nameSize": [35, 10],
                    "pins": [
                        {"pinNumber": "1", "pinName": "I2C_SDA", "x": 50, "y": 20, "rotation": 0},
                        {"pinNumber": "2", "pinName": "I2C_SCL", "x": 50, "y": 0, "rotation": 0},
                        {"pinNumber": "3", "pinName": "CLK_REF", "x": 50, "y": -20, "rotation": 0},
                        {"pinNumber": "4", "pinName": "CTRL_EN", "x": -50, "y": 10, "rotation": 180},
                    ],
                },
                {
                    "unit": "SOC_3UNIT_TEST.2",
                    "bbox": {"minX": -40.0, "minY": -35.0, "maxX": 40.0, "maxY": 35.0},
                    "nameSize": [35, 10],
                    "pins": [
                        {"pinNumber": "5", "pinName": "CLK_IN", "x": -50, "y": 20, "rotation": 180},
                        {"pinNumber": "6", "pinName": "AIN_P", "x": -50, "y": 0, "rotation": 180},
                        {"pinNumber": "7", "pinName": "AVDD", "x": -50, "y": -20, "rotation": 180},
                        {"pinNumber": "8", "pinName": "AGND", "x": 50, "y": -20, "rotation": 0},
                        {"pinNumber": "9", "pinName": "ADC_D0", "x": 50, "y": 20, "rotation": 0},
                    ],
                },
                {
                    "unit": "SOC_3UNIT_TEST.3",
                    "bbox": {"minX": -35.0, "minY": -30.0, "maxX": 35.0, "maxY": 30.0},
                    "nameSize": [35, 10],
                    "pins": [
                        {"pinNumber": "10", "pinName": "VDD1", "x": -45, "y": 15, "rotation": 180},
                        {"pinNumber": "11", "pinName": "VDD2", "x": -45, "y": -15, "rotation": 180},
                        {"pinNumber": "12", "pinName": "GND1", "x": 45, "y": 15, "rotation": 0},
                        {"pinNumber": "13", "pinName": "GND2", "x": 45, "y": -15, "rotation": 0},
                    ],
                },
            ],
        }
        cards = deepcopy(self.cards)
        cards[multi3["code"]] = multi3
        dump(self.root / "parts.json", snapshot(cards))
        doc = {
            "title": "MultiUnitSplitRegression",
            "paper": "A4",
            "rails": ["3V3", "3V3A", "GND", "AGND"],
            "returns": ["GND", "AGND"],
            "parts": {
                "U1": [
                    "T_MULTI3",
                    {
                        "1": "I2C_SDA", "2": "I2C_SCL", "3": "CLK_REF", "4": "CTRL_EN",
                        "5": "CLK_REF", "6": "AIN_P", "7": "3V3A", "8": "AGND", "9": "ADC_D0",
                        "10": "3V3", "11": "3V3", "12": "GND", "13": "GND",
                    },
                ],
                "R1": ["C25804", "3V3", "I2C_SDA"],
                "R2": ["C25804", "3V3", "I2C_SCL"],
                "C1": ["C30926", "3V3A", "AGND"],
                "C2": ["C30926", "3V3", "GND"],
                "C3": ["C30926", "3V3", "GND"],
            },
            "pages": [
                {
                    "id": "P_IO",
                    "title": "IOBank",
                    "zones": {"接口银行": ["U1@1", "R1", "R2"]},
                    "crossPage": {"CLK_REF": "out", "CTRL_EN": "in"},
                },
                {
                    "id": "P_CORE",
                    "title": "CoreAndPower",
                    "zones": {
                        "模拟银行": ["U1@2", "C1"],
                        "供电银行": ["U1@3", "C2", "C3"],
                    },
                    "crossPage": {"CLK_REF": "in", "ADC_D0": "out"},
                },
            ],
        }
        dump(self.root / "circuit.json", doc)
        res = self.cli("solve", self.root)
        self.assertEqual(res["status"], "offline_pass", res)
        self.assertEqual(res["inventory"]["crossings"], 0, res)
        self.assertEqual(res["pages"]["P_IO"]["algorithms"], {"接口银行": "fanout_ic"})
        self.assertEqual(
            res["pages"]["P_CORE"]["algorithms"],
            {"模拟银行": "fanout_ic", "供电银行": "fanout_ic"},
        )
        self.cli("check", self.root, "--report")
        chk = read(self.root / "report/check.json")
        self.assertEqual(chk["crossPageLinks"].get("CLK_REF"), ["P_CORE", "P_IO"])
        d_io = read(self.root / res["run"] / "P_IO/drawing.json")
        d_core = read(self.root / res["run"] / "P_CORE/drawing.json")
        self.assertTrue(any(m["net"] == "CLK_REF" and m["kind"] == "net_port_out" for m in d_io["marks"]))
        self.assertTrue(any(m["net"] == "CLK_REF" and m["kind"] == "net_port_in" for m in d_core["marks"]))
        self.assertTrue(any(m["net"] == "ADC_D0" and m["kind"] == "net_port_out" for m in d_core["marks"]))


if __name__ == "__main__":
    unittest.main()
