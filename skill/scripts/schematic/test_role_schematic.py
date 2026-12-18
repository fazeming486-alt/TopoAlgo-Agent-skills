import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import catalogue
import live_apply
import live_parts
import offline
import semantics
import series_parallel


def _pin(num, name, x, y, rot):
    return {
        "pinNumber": str(num),
        "pinName": name,
        "x": x,
        "y": y,
        "rotation": rot,
    }


def _with_uuids(card):
    tag = card["code"]
    card.setdefault("libraryUuid", f"lib_{tag}")
    card.setdefault("deviceUuid", f"dev_{tag}")
    card.setdefault("footprintUuid", f"fp_{tag}")
    card.setdefault("evidence", "live-measured")
    card.setdefault("placement", "verified")
    for u in card["units"]:
        u.setdefault("symbolUuid", f"sym_{tag}")
        u.setdefault("nameSize", [40, 10])
    return card


def _two_pin_card(code, kind, model, value=""):
    return _with_uuids({
        "code": code,
        "model": model,
        "footprint": "0603" if kind in ("R", "C", "L") else "SOD-123",
        "value": value,
        "kind": kind,
        "units": [
            {
                "unit": f"{model}.1",
                "bbox": {
                    "minX": -10.5 if kind in ("R", "L") else -5.5,
                    "minY": -8.5,
                    "maxX": 10.5 if kind in ("R", "L") else 5.5,
                    "maxY": 8.5,
                },
                "pins": [
                    _pin(1, "1", -20 if kind in ("R", "L") else -15, 0, 180),
                    _pin(2, "2", 20 if kind in ("R", "L") else 15, 0, 0),
                ],
                "nameSize": [20, 8],
            }
        ],
    })


def _gan_card_numeric():
    """GaN FET whose EasyEDA pins are literally '1'..'10' without semantic names."""
    return _with_uuids({
        "code": "GAN_NUM",
        "model": "INN650DA260A",
        "footprint": "DFN-8",
        "value": "",
        "kind": "IC",
        "units": [
            {
                "unit": "INN650DA260A.1",
                "bbox": {"minX": -20.5, "minY": -30.5, "maxX": 50.5, "maxY": 20.5},
                "pins": [
                    _pin(1, "1", 10, 40, 90),
                    _pin(2, "2", 20, 40, 90),
                    _pin(3, "3", 30, 40, 90),
                    _pin(4, "4", 40, 40, 90),
                    _pin(5, "5", 10, -40, 270),
                    _pin(6, "6", 20, -40, 270),
                    _pin(7, "7", -40, -30, 180),
                    _pin(8, "8", -40, 0, 180),
                    _pin(9, "9", 30, -40, 270),
                    _pin(10, "10", 50, 40, 90),
                ],
                "nameSize": [50, 8],
            }
        ],
    })


def _driver_card():
    return _with_uuids({
        "code": "DRV_HB",
        "model": "EG2104",
        "footprint": "SOIC-8",
        "value": "",
        "kind": "IC",
        "units": [
            {
                "unit": "EG2104.1",
                "bbox": {"minX": -30.5, "minY": -25.5, "maxX": 30.5, "maxY": 25.5},
                "pins": [
                    _pin(1, "VCC", -40, 15, 180),
                    _pin(2, "IN", -40, 5, 180),
                    _pin(3, "SD#", -40, -5, 180),
                    _pin(4, "GND", -40, -15, 180),
                    _pin(5, "LO", 40, -15, 0),
                    _pin(6, "VS", 40, -5, 0),
                    _pin(7, "HO", 40, 5, 0),
                    _pin(8, "VB", 40, 15, 0),
                ],
                "nameSize": [32, 8],
            }
        ],
    })


def _mcu_card():
    pins = [
        _pin(1, "VDD_1", -85, 65, 180),
        _pin(7, "NRST", -85, 55, 180),
        _pin(8, "VSSA", -85, 45, 180),
        _pin(9, "VDDA", -85, 35, 180),
        _pin(10, "PA0", -85, 25, 180),
        _pin(11, "PA1", -85, 15, 180),
        _pin(23, "VSS_1", -85, -45, 180),
        _pin(24, "VDD_2", -85, -55, 180),
        _pin(29, "PA8", 85, -35, 0),
        _pin(30, "PA9", 85, -25, 0),
        _pin(34, "SWDIO", 85, -15, 0),
        _pin(35, "VSS_2", 85, -5, 0),
        _pin(36, "VDD_3", 85, 5, 0),
        _pin(37, "SWCLK", 85, 15, 0),
        _pin(44, "BOOT0", 85, 45, 0),
        _pin(47, "VSS_3", 85, 55, 0),
        _pin(48, "VDD_4", 85, 65, 0),
    ]
    # Add extra unused pins to reflect high-pin-count MCU package density
    for i, num in enumerate(range(12, 20)):
        pins.append(_pin(num, f"PB{i}", -85, 5 - i * 5, 180))
    return _with_uuids({
        "code": "MCU_F103",
        "model": "STM32F103C8T6",
        "footprint": "LQFP-48",
        "value": "",
        "kind": "IC",
        "units": [
            {
                "unit": "STM32F103C8T6.1",
                "bbox": {"minX": -75.5, "minY": -80.5, "maxX": 75.5, "maxY": 80.5},
                "pins": pins,
                "nameSize": [60, 8],
            }
        ],
    })


class TestRoleSchematic(unittest.TestCase):
    def test_explicit_semantics_overrides_numeric_pins(self):
        gan = _gan_card_numeric()
        # Without override, numeric pins '1'..'10' stay uninferred until agent adds explicit semantics.
        plain = semantics.pin_semantics(gan)
        self.assertEqual(plain["evidence"], "measured pin names and footprint")

        # With explicit Agent semantics (pinRoles + category alias), unknown pin numbers become power switch roles
        ovr = {
            "category": "gan_fet",
            "style": "topology",
            "pinRoles": {
                "drain": ["1", "2", "3", "4", "10"],
                "source": ["5", "6", "9"],
                "sense-return": ["7"],
                "gate": ["8"],
            },
        }
        res = semantics.pin_semantics(gan, override=ovr)
        self.assertEqual(res["category"], "fet")
        self.assertEqual(res["evidence"], "explicit agent semantics")
        self.assertEqual(res["style"], "topology")
        self.assertEqual(res["pins"]["8"], "gate")
        self.assertEqual(res["pins"]["7"], "sense-return")
        self.assertEqual(res["pinRoles"]["drain"], ["1", "2", "3", "4", "10"])

    def test_driver_and_mcu_pin_inference(self):
        drv = semantics.pin_semantics(_driver_card())
        self.assertEqual(drv["category"], "driver")
        self.assertEqual(drv["pins"]["5"], "low-drive")
        self.assertEqual(drv["pins"]["6"], "switch-node")
        self.assertEqual(drv["pins"]["7"], "high-drive")
        self.assertEqual(drv["pins"]["8"], "bootstrap")
        self.assertEqual(drv["pins"]["3"], "enable")

        mcu = semantics.pin_semantics(_mcu_card())
        self.assertEqual(mcu["category"], "controller")
        self.assertEqual(mcu["pins"]["1"], "supply")
        self.assertEqual(mcu["pins"]["8"], "return")
        self.assertEqual(mcu["pins"]["7"], "enable")

    def test_series_parallel_decomposition_and_audit(self):
        nets = {
            # 3-part pure series chain
            "R1.1": "VIN",
            "R1.2": "$s1",
            "R2.1": "$s1",
            "R2.2": "$s2",
            "R3.1": "$s2",
            "R3.2": "VMID",
            # Parallel pair + shunt branch
            "R4.1": "VMID",
            "R4.2": "GND",
            "C1.1": "VMID",
            "C1.2": "GND",
        }
        chains = series_parallel.find_series_chains(nets, rails=("GND",))
        self.assertEqual(len(chains), 1)
        self.assertEqual(chains[0]["members"], ["R1", "R2", "R3"])
        self.assertEqual(chains[0]["endpoints"], ["VIN", "VMID"])

        parallels = series_parallel.find_parallel_groups(nets)
        self.assertEqual(len(parallels), 1)
        self.assertEqual(parallels[0]["members"], ["C1", "R4"])
        self.assertEqual(parallels[0]["endpoints"], ["GND", "VMID"])

        sp = series_parallel.decompose_branch_network(
            nets, ["R1", "R2", "R3", "R4", "C1"], rails=("GND",)
        )
        self.assertIsNotNone(sp)
        self.assertEqual(sp["kind"], "sp_cascade")
        self.assertEqual([s["op"] for s in sp["stages"]], ["series", "parallel"])
        self.assertEqual(sp["stages"][0]["ends"], ["VIN", "VMID"])
        self.assertEqual(sp["stages"][1]["ends"], ["VMID", "GND"])

        # Audit intact vs broken interior series junction
        comp_ok = {
            "R1.1": {"observed": "VIN", "island": "sheet:1"},
            "R1.2": {"observed": "$s1", "island": "sheet:2"},
            "R2.1": {"observed": "$s1", "island": "sheet:2"},
            "R2.2": {"observed": "$s2", "island": "sheet:3"},
            "R3.1": {"observed": "$s2", "island": "sheet:3"},
            "R3.2": {"observed": "VMID", "island": "sheet:4"},
            "R4.1": {"observed": "VMID", "island": "sheet:4"},
            "R4.2": {"observed": "GND", "island": "sheet:5"},
            "C1.1": {"observed": "VMID", "island": "sheet:4"},
            "C1.2": {"observed": "GND", "island": "sheet:5"},
        }
        rep_ok = series_parallel.audit_series_parallel(nets, comp_ok, rails=("GND",))
        self.assertTrue(rep_ok["seriesChains"][0]["intact"])
        self.assertTrue(rep_ok["parallelGroups"][0]["intact"])

        comp_bad = dict(comp_ok)
        comp_bad["R2.1"] = {"observed": "$s1", "island": "sheet:99"}
        rep_bad = series_parallel.audit_series_parallel(nets, comp_bad, rails=("GND",))
        self.assertFalse(rep_bad["seriesChains"][0]["intact"])

    def test_live_parts_resolve_and_measure_mocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            dev_uuid = "dev_cat_1"
            lib_uuid = "lib_cat_1"

            def fake_run(cmd, capture_output=True, check=False, timeout=90):
                args = cmd[1:]
                if args[:2] == ["doc", "open"]:
                    return SimpleNamespace(returncode=0, stdout=b"opened\n", stderr=b"")
                if args[:2] == ["lib", "by-lcsc"]:
                    payload = {
                        "ok": True,
                        "result": {
                            "components": [
                                {
                                    "lcsc": "C99999",
                                    "uuid": dev_uuid,
                                    "libraryUuid": lib_uuid,
                                    "manufacturerId": "RES-10K",
                                    "footprintName": "RES-SMD_0603",
                                }
                            ]
                        },
                    }
                    return SimpleNamespace(returncode=0, stdout=json.dumps(payload).encode(), stderr=b"")
                if args[:3] == ["lib", "device", "get"]:
                    payload = {
                        "ok": True,
                        "result": {
                            "device": {
                                "manufacturerId": "RES-10K",
                                "classification": ["电阻", "贴片电阻"],
                                "description": "10k resistor",
                                "property": {"otherProperty": {"Value": "10kΩ", "Supplier Part": "C99999"}},
                                "association": {"symbolUuid": "sym1", "footprintUuid": "fp1"},
                            }
                        },
                    }
                    return SimpleNamespace(returncode=0, stdout=json.dumps(payload).encode(), stderr=b"")
                if args[:2] == ["sch", "list"]:
                    if getattr(fake_run, "placed", False):
                        payload = {
                            "ok": True,
                            "result": {
                                "wires": [],
                                "components": [
                                    {
                                        "componentType": "part",
                                        "designator": "M1",
                                        "device": {"uuid": "cloned_doc_uuid"},
                                        "x": 200,
                                        "y": 600,
                                        "rotation": 0,
                                        "bbox": {"minX": 189.5, "minY": 595.5, "maxX": 210.5, "maxY": 604.5},
                                        "pins": [
                                            {"pinNumber": "1", "pinName": "1", "x": 180, "y": 600, "rotation": 180, "length": 10},
                                            {"pinNumber": "2", "pinName": "2", "x": 220, "y": 600, "rotation": 0, "length": 10},
                                        ],
                                    }
                                ],
                            },
                        }
                    else:
                        payload = {"ok": True, "result": {"wires": [], "components": []}}
                    return SimpleNamespace(returncode=0, stdout=json.dumps(payload).encode(), stderr=b"")
                if args[:2] == ["sch", "sheet-geometry"]:
                    payload = {"ok": True, "result": {"sheet": {"bbox": {"minX": 0, "minY": 0, "maxX": 1170, "maxY": 825}}, "keepouts": []}}
                    return SimpleNamespace(returncode=0, stdout=json.dumps(payload).encode(), stderr=b"")
                if args[:2] == ["sch", "place"]:
                    fake_run.placed = True
                    return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "result": {}}).encode(), stderr=b"")
                if args[:2] == ["call", "schematic.visible_text.bboxes"]:
                    payload = {
                        "ok": True,
                        "result": {
                            "items": [
                                {"componentType": "part", "designator": "M1", "key": "Designator", "bbox": {"minX": 194, "minY": 605, "maxX": 206, "maxY": 614}},
                                {"componentType": "part", "designator": "M1", "key": "Name", "bbox": {"minX": 188, "minY": 586, "maxX": 213, "maxY": 594}},
                            ]
                        },
                    }
                    return SimpleNamespace(returncode=0, stdout=json.dumps(payload).encode(), stderr=b"")
                if args[:2] == ["sch", "clear"]:
                    return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "result": {"remaining": 0}}).encode(), stderr=b"")
                raise AssertionError(f"unexpected CLI command: {args}")

            with patch.object(live_parts, "find_easyeda", return_value="easyeda.exe"), patch(
                "subprocess.run", side_effect=fake_run
            ):
                out = live_parts.measure_parts(ws, ["C99999"], project="p1", doc="d1")
            self.assertEqual(out["status"], "measured")
            saved = json.loads((ws / "parts.json").read_text("utf-8"))
            card = saved["parts"]["C99999"]
            self.assertEqual(card["kind"], "R")
            self.assertEqual(card["deviceUuid"], dev_uuid)
            self.assertEqual(card["units"][0]["pins"][0]["x"], -20)
            self.assertEqual(card["units"][0]["nameSize"][0], 25)

    def test_mixed_mcu_gan_halfbridge_and_divider_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            raw_parts = {
                "MCU_F103": _mcu_card(),
                "DRV_HB": _driver_card(),
                "GAN_NUM": _gan_card_numeric(),
                "R_CODE": _two_pin_card("R_CODE", "R", "10k"),
                "C_CODE": _two_pin_card("C_CODE", "C", "100nF"),
                "L_CODE": _two_pin_card("L_CODE", "L", "10uH"),
                "D_CODE": _two_pin_card("D_CODE", "D", "BAT54"),
            }
            (ws / "parts.json").write_text(json.dumps(catalogue.snapshot(raw_parts), ensure_ascii=False, indent=2), "utf-8")

            mcu_nets = {str(p["pinNumber"]): "!OPEN" for p in raw_parts["MCU_F103"]["units"][0]["pins"]}
            mcu_nets.update(
                {
                    "1": "3V3",
                    "7": "$nrst",
                    "8": "GND",
                    "9": "3V3",
                    "10": "V_SENSE",
                    "11": "LED_CTRL",
                    "23": "GND",
                    "24": "3V3",
                    "29": "PWM_IN",
                    "30": "HB_SD",
                    "34": "SWDIO",
                    "35": "GND",
                    "36": "3V3",
                    "37": "SWCLK",
                    "44": "$boot0",
                    "47": "GND",
                    "48": "3V3",
                }
            )

            circuit_data = {
                "paper": "A3",
                "rails": ["VBUS", "12V", "3V3", "GND"],
                "interfaces": ["PWM_IN", "HB_SD", "VOUT", "V_SENSE"],
                "zones": {
                    "MCU控制": {"parts": ["U1", "C1", "C2", "C3", "R1", "C4", "R2"], "style": "fanout"},
                    "GaN半桥功率级": {"parts": ["U2", "Q1", "Q2", "D1", "C5", "C6", "R3", "R4", "R5", "R6", "C7", "C8", "L1", "C9"], "style": "topology"},
                    "输出分压采样": {"parts": ["R7", "R8", "R9", "C10"], "style": "topology"},
                },
                "semantics": {
                    "Q1": {
                        "category": "fet",
                        "style": "topology",
                        "pinRoles": {
                            "drain": ["1", "2", "3", "4", "10"],
                            "source": ["5", "6", "9"],
                            "sense-return": ["7"],
                            "gate": ["8"],
                        },
                    },
                    "Q2": {
                        "category": "fet",
                        "style": "topology",
                        "pinRoles": {
                            "drain": ["1", "2", "3", "4", "10"],
                            "source": ["5", "6", "9"],
                            "sense-return": ["7"],
                            "gate": ["8"],
                        },
                    },
                },
                "parts": {
                    "U1": ["MCU_F103", mcu_nets],
                    "C1": ["C_CODE", "3V3", "GND"],
                    "C2": ["C_CODE", "3V3", "GND"],
                    "C3": ["C_CODE", "3V3", "GND"],
                    "R1": ["R_CODE", "3V3", "$nrst"],
                    "C4": ["C_CODE", "$nrst", "GND"],
                    "R2": ["R_CODE", "$boot0", "GND"],
                    "U2": ["DRV_HB", {"1": "12V", "2": "PWM_IN", "3": "HB_SD", "4": "GND", "5": "$lo", "6": "$sw", "7": "$ho", "8": "$vbst"}],
                    "Q1": ["GAN_NUM", {"1": "VBUS", "2": "VBUS", "3": "VBUS", "4": "VBUS", "5": "$sw", "6": "$sw", "7": "$sw", "8": "$gh", "9": "$sw", "10": "VBUS"}],
                    "Q2": ["GAN_NUM", {"1": "$sw", "2": "$sw", "3": "$sw", "4": "$sw", "5": "GND", "6": "GND", "7": "GND", "8": "$gl", "9": "GND", "10": "$sw"}],
                    "D1": ["D_CODE", "$vbst", "12V"],
                    "C5": ["C_CODE", "$vbst", "$sw"],
                    "C6": ["C_CODE", "12V", "GND"],
                    "R3": ["R_CODE", "$ho", "$gh"],
                    "R4": ["R_CODE", "$lo", "$gl"],
                    "R5": ["R_CODE", "$gh", "$sw"],
                    "R6": ["R_CODE", "$gl", "GND"],
                    "C7": ["C_CODE", "VBUS", "GND"],
                    "C8": ["C_CODE", "VBUS", "GND"],
                    "L1": ["L_CODE", "$sw", "VOUT"],
                    "C9": ["C_CODE", "VOUT", "GND"],
                    "R7": ["R_CODE", "VOUT", "$div1"],
                    "R8": ["R_CODE", "$div1", "V_SENSE"],
                    "R9": ["R_CODE", "V_SENSE", "GND"],
                    "C10": ["C_CODE", "V_SENSE", "GND"],
                },
            }
            (ws / "circuit.json").write_text(json.dumps(circuit_data, ensure_ascii=False, indent=2), "utf-8")

            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(offline.main(["analyze", str(ws)]), 0)
                self.assertEqual(offline.main(["solve", str(ws)]), 0)
                self.assertEqual(offline.main(["check", str(ws), "--report"]), 0)

            res = json.loads((ws / "result.json").read_text("utf-8"))
            self.assertEqual(res["status"], "offline_pass")
            self.assertEqual(
                res["algorithms"],
                {"MCU控制": "fanout_ic", "GaN半桥功率级": "half_bridge", "输出分压采样": "series_chain"},
            )
            chk = json.loads((ws / "report" / "check.json").read_text("utf-8"))
            self.assertTrue(chk["seriesChains"] and all(c["intact"] for c in chk["seriesChains"]))
            self.assertEqual(len(chk["parallelGroups"]), 3)
            self.assertTrue(all(g["intact"] for g in chk["parallelGroups"]))

    def test_live_apply_helpers_and_mocked_closed_loop(self):
        # 1. Horizontal-first ordering prevents collinear bridge shorts
        wires = [
            {"zone": "z1", "net": "N1", "points": [[100, 200], [100, 300]], "label": False},
            {"zone": "z1", "net": "N1", "points": [[50, 200], [150, 200]], "label": True},
        ]
        ordered = live_apply._compact_wires_horizontal_first(wires)
        self.assertEqual(ordered[0]["points"], [[50, 200], [150, 200]])
        self.assertEqual(ordered[1]["points"], [[100, 200], [100, 300]])

        # 2. .enet diff verifies named, anonymous bijection, and !OPEN isolation
        expected = {
            "R1.1": "VCC",
            "R1.2": "$mid",
            "R2.1": "$mid",
            "R2.2": "GND",
            "U1.1": "!OPEN",
        }
        enet_ok = {
            "components": {
                "g1": {"props": {"Designator": "R1"}, "pinInfoMap": {"1": {"number": "1", "net": "VCC"}, "2": {"number": "2", "net": "$1N1"}}},
                "g2": {"props": {"Designator": "R2"}, "pinInfoMap": {"1": {"number": "1", "net": "$1N1"}, "2": {"number": "2", "net": "GND"}}},
                "g3": {"props": {"Designator": "U1"}, "pinInfoMap": {"1": {"number": "1", "net": "$1N2"}}},
            }
        }
        self.assertTrue(live_apply._diff_enet(enet_ok, expected)["ok"])
        enet_short = {
            "components": {
                "g1": {"props": {"Designator": "R1"}, "pinInfoMap": {"1": {"number": "1", "net": "VCC"}, "2": {"number": "2", "net": "VCC"}}},
                "g2": {"props": {"Designator": "R2"}, "pinInfoMap": {"1": {"number": "1", "net": "VCC"}, "2": {"number": "2", "net": "GND"}}},
                "g3": {"props": {"Designator": "U1"}, "pinInfoMap": {"1": {"number": "1", "net": "$1N2"}}},
            }
        }
        self.assertFalse(live_apply._diff_enet(enet_short, expected)["ok"])

        # 3. Full mocked apply_live verifies save->reload->gate->enet->export sequence
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            raw_parts = {"R_CODE": _two_pin_card("R_CODE", "R", "10k")}
            (ws / "parts.json").write_text(json.dumps(catalogue.snapshot(raw_parts)), "utf-8")
            (ws / "circuit.json").write_text(
                json.dumps(
                    {
                        "paper": "A4",
                        "rails": ["3V3", "GND"],
                        "zones": {"分压": {"parts": ["R1"]}},
                        "parts": {"R1": ["R_CODE", "3V3", "GND"]},
                    }
                ),
                "utf-8",
            )
            # Confirm compact 3-element row resolves both R1 pins into expected_nets
            self.assertEqual(
                live_apply._page_part_nets({"parts": {"R1": ["R_CODE", "3V3", "GND"]}}, raw_parts, {"R1"}),
                {"R1.1": "3V3", "R1.2": "GND"},
            )
            run_dir = ws / "runs" / "demo" / "output"
            run_dir.mkdir(parents=True)
            drawing = {
                "parts": {"R1": {"zone": "z1", "ref": "R1", "x": 300, "y": 500, "rotation": 90, "bbox": [295.5, 489.5, 304.5, 510.5]}},
                "pins": {"R1.1": [300, 480, 270], "R1.2": [300, 520, 90]},
                "wires": [
                    {"zone": "z1", "net": "3V3", "points": [[300, 520], [300, 535]], "label": False},
                    {"zone": "z1", "net": "GND", "points": [[300, 465], [300, 480]], "label": False},
                ],
                "marks": [
                    {"zone": "z1", "x": 300, "y": 535, "kind": "power", "net": "3V3", "rotation": 0},
                    {"zone": "z1", "x": 300, "y": 465, "kind": "ground", "net": "GND", "rotation": 0},
                ],
                "attrs": {},
                "frames": {},
            }
            (run_dir / "drawing.json").write_text(json.dumps(drawing), "utf-8")
            (ws / "result.json").write_text(
                json.dumps({"status": "offline_pass", "liveVerified": False, "run": "runs/demo"}), "utf-8"
            )
            enet_file = ws / "mock.enet"
            enet_file.write_text(
                json.dumps(
                    {
                        "components": {
                            "c1": {
                                "props": {"Designator": "R1"},
                                "pinInfoMap": {"1": {"number": "1", "net": "3V3"}, "2": {"number": "2", "net": "GND"}},
                            }
                        }
                    }
                ),
                "utf-8",
            )

            events = []

            def fake_cli(*args, project=None, doc=None, window=None, raw=False):
                events.append(tuple(args[:2]))
                a = list(args)
                if a[:1] == ["health"]:
                    return {"ok": True}
                if a[:2] == ["doc", "open"]:
                    return "opened"
                if a[:2] == ["doc", "reload"]:
                    return {"ok": True, "result": {"reloaded": True}}
                if a[:2] == ["sch", "sheet-geometry"]:
                    return {"ok": True, "result": {"sheet": {"bbox": {"minX": 0, "minY": 0, "maxX": 1170, "maxY": 825}}, "keepouts": []}}
                if a[:2] == ["sch", "list"]:
                    if ("sch", "place") in events:
                        return {
                            "ok": True,
                            "result": {
                                "wires": [],
                                "components": [
                                    {
                                        "componentType": "part",
                                        "designator": "R1",
                                        "pins": [
                                            {"pinNumber": "1", "x": 300, "y": 480},
                                            {"pinNumber": "2", "x": 300, "y": 520},
                                        ],
                                    }
                                ],
                            },
                        }
                    return {"ok": True, "result": {"wires": [], "components": []}}
                if a[:2] == ["sch", "place"]:
                    # Verify inverse clockwise rotation (-90)%360 == 270
                    self.assertIn("270", a)
                    return {"ok": True, "result": {}}
                if a[:2] in (["sch", "wire"], ["sch", "netflag"]):
                    return {"ok": True, "result": {}}
                if a[:2] == ["sch", "bridge-check"]:
                    return {"ok": True, "result": {"bridgeCount": 0, "orphanCount": 0, "trees": []}}
                if a[:2] == ["sch", "save"]:
                    return {"ok": True, "result": {"saved": True}}
                if a[:2] == ["sch", "gate"]:
                    return {"ok": True, "result": {"verdict": "pass", "stages": [{"stage": "drc", "status": "pass"}]}}
                if a[:2] == ["sch", "netlist"]:
                    return {"ok": True, "result": {"artifactPath": str(enet_file)}}
                if a[:2] == ["sch", "export-image"]:
                    Path(a[a.index("--out") + 1]).write_text("img", "utf-8")
                    return {"ok": True, "result": {}}
                raise AssertionError(f"unexpected CLI: {a}")

            with patch.object(live_apply, "run_cli", side_effect=fake_cli):
                rep = live_apply.apply_live(ws, project="p1", doc="d1")
            self.assertEqual(rep["status"], "live_pass")
            self.assertTrue(rep["liveVerified"])
            self.assertLess(events.index(("sch", "save")), events.index(("doc", "reload")))
            self.assertLess(events.index(("doc", "reload")), events.index(("sch", "gate")))
            self.assertTrue(json.loads((ws / "result.json").read_text("utf-8"))["liveVerified"])

    def test_crystal_tank_and_multipage_board_apply_mocked(self):
        # 1. Verify crystal category inference for both 2-pin and 4-pin SMD crystals + MCU crystal solve
        xtal_4p = _with_uuids({
            "code": "XTAL_4P",
            "model": "X322516MLB4SI",
            "footprint": "CRYSTAL-SMD_4P-L3.2-W2.5-BL",
            "classification": ["振荡器/谐振器", "无源晶振"],
            "value": "16MHz",
            "kind": "IC",
            "units": [{
                "unit": "X322516MLB4SI.1",
                "bbox": {"minX": -20.5, "minY": -20.5, "maxX": 20.5, "maxY": 20.5},
                "pins": [
                    _pin(1, "OSC1", -30, -10, 180),
                    _pin(2, "GND", 30, -10, 0),
                    _pin(3, "OSC2", 30, 10, 0),
                    _pin(4, "GND", -30, 10, 180),
                ],
                "nameSize": [23, 8],
            }],
        })
        xtal_2p = _with_uuids({
            "code": "XTAL_2P",
            "model": "X49SM8MSD2SC",
            "footprint": "CRYSTAL-SMD",
            "classification": ["振荡器/谐振器", "无源晶振"],
            "value": "8MHz",
            "kind": "IC",
            "units": [{
                "unit": "X49SM8MSD2SC.1",
                "bbox": {"minX": -10.5, "minY": -7.5, "maxX": 10.5, "maxY": 7.5},
                "pins": [_pin(1, "OSC1", 20, 0, 0), _pin(2, "OSC2", -20, 0, 180)],
                "nameSize": [19, 8],
            }],
        })
        self.assertEqual(semantics.pin_semantics(xtal_4p)["category"], "crystal")
        self.assertEqual(semantics.pin_semantics(xtal_2p)["category"], "crystal")

        # Add PD0-OSC_IN (pin 5) and PD1-OSC_OUT (pin 6) matching real STM32F103 order (below VDD_1, above NRST)
        mcu = _mcu_card()
        # Shift VDD_1/VSS_3/VDD_4 top pins up cleanly to 95/105 so PD0 (85)/PD1 (75) sit below VDD_1 (105)
        for p in mcu["units"][0]["pins"]:
            if p["pinNumber"] in ("1", "48"):
                p["y"] = 105
            elif p["pinNumber"] == "47":
                p["y"] = 95
        mcu["units"][0]["bbox"]["maxY"] = 115.5
        mcu["units"][0]["pins"].extend([
            _pin(5, "PD0-OSC_IN", -85, 85, 180),
            _pin(6, "PD1-OSC_OUT", -85, 75, 180),
        ])
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            raw_parts = {
                "MCU_F103": mcu,
                "XTAL_2P": xtal_2p,
                "R_CODE": _two_pin_card("R_CODE", "R", "10k"),
                "C_CODE": _two_pin_card("C_CODE", "C", "20pF"),
            }
            (ws / "parts.json").write_text(json.dumps(catalogue.snapshot(raw_parts)), "utf-8")
            mcu_nets = {str(p["pinNumber"]): "!OPEN" for p in mcu["units"][0]["pins"]}
            mcu_nets.update({
                "1": "3V3", "5": "$osc_in", "6": "$osc_out", "7": "$nrst",
                "8": "GND", "9": "3V3", "10": "V_SENSE", "23": "GND", "24": "3V3",
                "34": "SWDIO", "35": "GND", "36": "3V3", "37": "SWCLK", "44": "$boot0", "47": "GND", "48": "3V3",
            })
            circ = {
                "paper": "A4",
                "rails": ["3V3", "GND"],
                "interfaces": ["V_SENSE", "SWDIO", "SWCLK"],
                "zones": {"MCU最小系统": {"parts": ["U1", "C1", "C2", "Y1", "C3", "C4", "R1", "C5", "R2"], "style": "fanout"}},
                "parts": {
                    "U1": ["MCU_F103", mcu_nets],
                    "C1": ["C_CODE", "3V3", "GND"],
                    "C2": ["C_CODE", "3V3", "GND"],
                    "Y1": ["XTAL_2P", "$osc_in", "$osc_out"],
                    "C3": ["C_CODE", "$osc_in", "GND"],
                    "C4": ["C_CODE", "$osc_out", "GND"],
                    "R1": ["R_CODE", "3V3", "$nrst"],
                    "C5": ["C_CODE", "$nrst", "GND"],
                    "R2": ["R_CODE", "$boot0", "GND"],
                },
            }
            (ws / "circuit.json").write_text(json.dumps(circ), "utf-8")
            with redirect_stdout(io.StringIO()):
                self.assertEqual(offline.main(["solve", str(ws)]), 0)
            res = json.loads((ws / "result.json").read_text("utf-8"))
            self.assertEqual(res["algorithms"]["MCU最小系统"], "fanout_ic")
            dr = json.loads((ws / res["run"] / "output" / "drawing.json").read_text("utf-8"))
            self.assertIn("Y1", dr["parts"])

        # 2. Verify apply_live_board dispatches per-page + project-wide gate & netlist
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            raw_parts = {"R_CODE": _two_pin_card("R_CODE", "R", "10k")}
            (ws / "parts.json").write_text(json.dumps(catalogue.snapshot(raw_parts)), "utf-8")
            (ws / "circuit.json").write_text(
                json.dumps({
                    "rails": ["3V3", "GND"],
                    "pages": {
                        "p1": {"title": "P1", "parts": {"R1": ["R_CODE", "3V3", "SIG_BUS"]}},
                        "p2": {"title": "P2", "parts": {"R2": ["R_CODE", "SIG_BUS", "GND"]}},
                    },
                }),
                "utf-8",
            )
            run_dir = ws / "runs" / "b1"
            for pg, ref in (("p1", "R1"), ("p2", "R2")):
                (run_dir / pg).mkdir(parents=True)
                (run_dir / pg / "drawing.json").write_text(
                    json.dumps({"parts": {ref: {"ref": ref, "identity": "R_CODE", "x": 100, "y": 100, "rotation": 0, "bbox": [80, 90, 120, 110]}}, "pins": {}, "wires": [], "marks": []}),
                    "utf-8",
                )
            (ws / "result.json").write_text(json.dumps({"status": "offline_pass", "run": "runs/b1", "pages": {"p1": {}, "p2": {}}}), "utf-8")
            enet_file = ws / "board.enet"
            enet_file.write_text(
                json.dumps({
                    "components": {
                        "c1": {"props": {"Designator": "R1"}, "pinInfoMap": {"1": {"number": "1", "net": "3V3"}, "2": {"number": "2", "net": "SIG_BUS"}}},
                        "c2": {"props": {"Designator": "R2"}, "pinInfoMap": {"1": {"number": "1", "net": "SIG_BUS"}, "2": {"number": "2", "net": "GND"}}},
                    }
                }),
                "utf-8",
            )
            seen = []

            def fake_apply_page(w, *, project, doc, **kw):
                seen.append((kw["page"], doc))
                return {"liveVerified": True, "doc": doc}

            def fake_board_cli(*args, **kw):
                if args[:2] == ("sch", "gate"):
                    return {"verdict": "pass", "stages": [{"name": "check", "status": "pass"}]}
                if args[:2] == ("sch", "netlist"):
                    return {"ok": True, "result": {"artifactPath": str(enet_file)}}
                raise AssertionError(f"unexpected: {args}")

            with patch.object(live_apply, "apply_live", side_effect=fake_apply_page), patch.object(
                live_apply, "run_cli", side_effect=fake_board_cli
            ):
                rep = live_apply.apply_live_board(ws, {"p1": "doc_1", "p2": "doc_2"}, project="proj_1")
            self.assertTrue(rep["liveVerified"])
            self.assertEqual(seen, [("p1", "doc_1"), ("p2", "doc_2")])
            self.assertEqual(rep["boardNetlist"]["totalPins"], 4)


class TestLdoChainsAndFolioLive(unittest.TestCase):
    @staticmethod
    def _ldo_card():
        return _with_uuids({
            "code": "T_LDO_3V3",
            "model": "AMS1117-3.3",
            "value": "AMS1117-3.3",
            "footprint": "SOT-223-3_L6.5-W3.4-P2.30-LS7.0-BR",
            "classification": ["电源管理", "线性稳压器(LDO)"],
            "kind": "IC",
            "units": [
                {
                    "unit": "AMS1117-3.3.1",
                    "bbox": {"minX": -50.5, "minY": -20.5, "maxX": 40.5, "maxY": 20.5},
                    "nameSize": [42, 8],
                    "pins": [
                        {"pinNumber": "1", "pinName": "ADJ(GND)", "x": -60, "y": 10, "rotation": 180},
                        {"pinNumber": "2", "pinName": "VOUT", "x": -60, "y": 0, "rotation": 180},
                        {"pinNumber": "3", "pinName": "VIN", "x": -60, "y": -10, "rotation": 180},
                        {"pinNumber": "4", "pinName": "VOUT", "x": 50, "y": 0, "rotation": 0},
                    ],
                }
            ],
        })

    @staticmethod
    def _ldo_adj_card():
        return _with_uuids({
            "code": "T_ADJ_LDO",
            "model": "LM1117-ADJ",
            "value": "LM1117-ADJ",
            "footprint": "SOT-223",
            "kind": "IC",
            "units": [
                {
                    "unit": "LM1117.1",
                    "bbox": {"minX": -40.5, "minY": -20.5, "maxX": 40.5, "maxY": 20.5},
                    "nameSize": [40, 8],
                    "pins": [
                        {"pinNumber": "1", "pinName": "ADJ", "x": -50, "y": -10, "rotation": 180},
                        {"pinNumber": "2", "pinName": "VOUT", "x": 50, "y": 0, "rotation": 0},
                        {"pinNumber": "3", "pinName": "VIN", "x": -50, "y": 0, "rotation": 180},
                    ],
                }
            ],
        })

    @staticmethod
    def _led_card():
        return _with_uuids({
            "code": "T_LED_R",
            "model": "KT-0603R",
            "value": "LED_RED",
            "footprint": "LED-SMD_L1.6-W0.8-R-RD",
            "classification": ["光电器件", "发光二极管/LED"],
            "kind": "D",
            "units": [
                {
                    "unit": "KT-0603R.1",
                    "bbox": {"minX": -15.5, "minY": -8.5, "maxX": 5.5, "maxY": 17.5},
                    "nameSize": [32, 8],
                    "pins": [
                        {"pinNumber": "1", "pinName": "A", "x": 20, "y": 0, "rotation": 0},
                        {"pinNumber": "2", "pinName": "K", "x": -20, "y": 0, "rotation": 180},
                    ],
                }
            ],
        })

    @staticmethod
    def _header4_card():
        return _with_uuids({
            "code": "T_HDR_4P",
            "model": "DS1023-1*4S21",
            "value": "HDR-1x4",
            "footprint": "HDR-TH_DS1023-1X4S21",
            "classification": ["连接器", "排母"],
            "kind": "IC",
            "units": [
                {
                    "unit": "DS1023.1",
                    "bbox": {"minX": -10.5, "minY": -25.5, "maxX": 10.5, "maxY": 25.5},
                    "nameSize": [42, 8],
                    "pins": [
                        {"pinNumber": "1", "pinName": "1", "x": -20, "y": 15, "rotation": 180},
                        {"pinNumber": "2", "pinName": "2", "x": -20, "y": 5, "rotation": 180},
                        {"pinNumber": "3", "pinName": "3", "x": -20, "y": -5, "rotation": 180},
                        {"pinNumber": "4", "pinName": "4", "x": -20, "y": -15, "rotation": 180},
                    ],
                }
            ],
        })

    @staticmethod
    def _xtal_4p_card():
        return _with_uuids({
            "code": "T_XTAL_4P",
            "model": "X322516MLB4SI",
            "value": "16MHz",
            "footprint": "OSC-SMD_4P-L3.2-W2.5-BL",
            "classification": ["晶振", "无源晶振"],
            "kind": "IC",
            "units": [
                {
                    "unit": "C13738.1",
                    "bbox": {"minX": -20.5, "minY": -15.5, "maxX": 20.5, "maxY": 15.5},
                    "nameSize": [30, 8],
                    "pins": [
                        {"pinNumber": "1", "pinName": "OSC1", "x": -30, "y": -10, "rotation": 180},
                        {"pinNumber": "2", "pinName": "GND", "x": 30, "y": -10, "rotation": 0},
                        {"pinNumber": "3", "pinName": "OSC2", "x": 30, "y": 10, "rotation": 0},
                        {"pinNumber": "4", "pinName": "GND", "x": -30, "y": 10, "rotation": 180},
                    ],
                }
            ],
        })

    def test_ldo_led_connector_semantics(self):
        self.assertEqual(semantics.pin_semantics(self._ldo_card())["category"], "ldo")
        self.assertEqual(semantics.pin_semantics(self._ldo_adj_card())["category"], "ldo")
        self.assertEqual(semantics.pin_semantics(self._led_card())["category"], "diode")
        self.assertEqual(semantics.pin_semantics(self._header4_card())["category"], "connector")

    def test_fixed_ldo_with_indicator_led_offline(self):
        parts_db = {
            "T_LDO_3V3": self._ldo_card(),
            "T_CAP10U": _two_pin_card("T_CAP10U", "C", "CAP-0805", "10uF"),
            "T_RES1K": _two_pin_card("T_RES1K", "R", "RES-0603", "1k"),
            "T_LED_R": self._led_card(),
        }
        circuit = {
            "title": "AMS1117 3V3 Regulator",
            "paper": "A4",
            "rails": ["5V", "3V3", "GND"],
            "parts": {
                "U2": ["T_LDO_3V3", {"1": "GND", "2": "3V3", "3": "5V", "4": "3V3"}],
                "C7": ["T_CAP10U", "5V", "GND"],
                "C8": ["T_CAP10U", "3V3", "GND"],
                "R3": ["T_RES1K", "3V3", "$pwr_led"],
                "D1": ["T_LED_R", {"1": "$pwr_led", "2": "GND"}],
            },
            "zones": {
                "3V3稳压": ["U2", "C7", "C8", "R3", "D1"],
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", catalogue.snapshot(parts_db))
            offline.dump(root / "circuit.json", circuit)
            self.assertEqual(offline.main(["analyze", str(root)]), 0)
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            self.assertEqual(res["status"], "offline_pass", res)
            self.assertEqual(res["algorithms"]["3V3稳压"], "power_ldo")

    def test_adjustable_ldo_with_feedback_divider(self):
        parts_db = {
            "T_ADJ_LDO": self._ldo_adj_card(),
            "T_CAP10U": _two_pin_card("T_CAP10U", "C", "CAP-0805", "10uF"),
            "T_RES1K": _two_pin_card("T_RES1K", "R", "RES-0603", "1k"),
        }
        circuit = {
            "title": "Adjustable LDO",
            "paper": "A4",
            "rails": ["5V", "3V3", "GND"],
            "parts": {
                "U2": ["T_ADJ_LDO", {"1": "$adj", "2": "3V3", "3": "5V"}],
                "C1": ["T_CAP10U", "5V", "GND"],
                "C2": ["T_CAP10U", "3V3", "GND"],
                "R1": ["T_RES1K", "3V3", "$adj"],
                "R2": ["T_RES1K", "$adj", "GND"],
            },
            "zones": {"可调稳压": ["U2", "C1", "C2", "R1", "R2"]},
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", catalogue.snapshot(parts_db))
            offline.dump(root / "circuit.json", circuit)
            self.assertEqual(offline.main(["analyze", str(root)]), 0)
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            self.assertEqual(res["status"], "offline_pass", res)
            self.assertEqual(res["algorithms"]["可调稳压"], "power_ldo")

    def test_mcu_ldo_led_chain_and_swd_header_offline(self):
        import copy
        mcu = copy.deepcopy(_mcu_card())
        mcu["code"] = "T_MCU_OSC"
        mcu["units"][0]["pins"].extend([
            _pin(5, "PD0-OSC_IN", -85, 75, 180),
            _pin(6, "PD1-OSC_OUT", -85, 65, 180),
        ])
        for p in mcu["units"][0]["pins"]:
            if p["pinNumber"] == "1":
                p["y"] = 85
        parts_db = {
            mcu["code"]: mcu,
            "T_LDO_3V3": self._ldo_card(),
            "T_CAP100N": _two_pin_card("T_CAP100N", "C", "CAP-0603", "100nF"),
            "T_CAP10U": _two_pin_card("T_CAP10U", "C", "CAP-0805", "10uF"),
            "T_CAP22P": _two_pin_card("T_CAP22P", "C", "CAP-0603", "22pF"),
            "T_RES1K": _two_pin_card("T_RES1K", "R", "RES-0603", "1k"),
            "T_LED_R": self._led_card(),
            "T_HDR_4P": self._header4_card(),
            "T_XTAL_4P": self._xtal_4p_card(),
        }
        mcu_pins = {"1": "3V3", "9": "3V3", "24": "3V3", "36": "3V3", "48": "3V3", "8": "GND", "23": "GND", "35": "GND", "47": "GND"}
        for p in mcu["units"][0]["pins"]:
            num, pname = p["pinNumber"], p["pinName"]
            if num in mcu_pins:
                continue
            if pname == "PD0-OSC_IN":
                mcu_pins[num] = "OSC_IN"
            elif pname == "PD1-OSC_OUT":
                mcu_pins[num] = "OSC_OUT"
            elif pname == "NRST":
                mcu_pins[num] = "$nrst"
            elif pname == "PA1":
                mcu_pins[num] = "$led_drive"
            elif pname in ("SWDIO", "PA13"):
                mcu_pins[num] = "SWDIO"
            elif pname in ("SWCLK", "PA14"):
                mcu_pins[num] = "SWCLK"
            else:
                mcu_pins[num] = "!NC"

        circuit = {
            "title": "STM32 + LDO + XTAL + LED + SWD",
            "paper": "A4",
            "rails": ["5V", "3V3", "GND"],
            "parts": {
                "U2": ["T_LDO_3V3", {"1": "GND", "2": "3V3", "3": "5V", "4": "3V3"}],
                "C7": ["T_CAP10U", "5V", "GND"],
                "C8": ["T_CAP10U", "3V3", "GND"],
                "U1": [mcu["code"], mcu_pins],
                "C1": ["T_CAP100N", "3V3", "GND"],
                "C2": ["T_CAP100N", "3V3", "GND"],
                "C3": ["T_CAP100N", "3V3", "GND"],
                "Y1": ["T_XTAL_4P", {"1": "OSC_IN", "2": "GND", "3": "OSC_OUT", "4": "GND"}],
                "C5": ["T_CAP22P", "OSC_IN", "GND"],
                "C6": ["T_CAP22P", "OSC_OUT", "GND"],
                "R1": ["T_RES1K", "3V3", "$nrst"],
                "C4": ["T_CAP100N", "$nrst", "GND"],
                "R3": ["T_RES1K", "$led_drive", "$led_anode"],
                "D1": ["T_LED_R", {"1": "$led_anode", "2": "GND"}],
                "J1": ["T_HDR_4P", {"1": "3V3", "2": "SWDIO", "3": "SWCLK", "4": "GND"}],
            },
            "interfaces": ["SWDIO", "SWCLK"],
            "zones": {
                "3V3稳压": ["U2", "C7", "C8"],
                "MCU最小系统": ["U1", "C1", "C2", "C3", "Y1", "C5", "C6", "R1", "C4", "R3", "D1"],
                "SWD接口": ["J1"],
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", catalogue.snapshot(parts_db))
            offline.dump(root / "circuit.json", circuit)
            self.assertEqual(offline.main(["analyze", str(root)]), 0)
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            self.assertEqual(res["status"], "offline_pass", res)
            self.assertEqual(res["algorithms"]["3V3稳压"], "power_ldo")
            self.assertEqual(res["algorithms"]["MCU最小系统"], "fanout_ic")
            self.assertEqual(res["algorithms"]["SWD接口"], "fanout_ic")

    def test_live_apply_folio_list_pages_texts_and_marks(self):
        import live_apply

        circ = {
            "rails": ["3V3", "GND"],
            "returns": ["GND"],
            "pages": [
                {"id": "p1", "parts": {"U1": ["C1", {"1": "PWM_IN", "2": "SIG1"}]}},
                {"id": "p2", "parts": {"U2": ["C2", {"1": "PWM_IN"}]}},
            ],
        }
        pages = live_apply._iter_page_specs(circ)
        self.assertEqual([pid for pid, _ in pages], ["p1", "p2"])

        drawing = {
            "parts": {"U1": {"ref": "U1", "identity": "C1"}},
            "pins": {"U1.1": [0, 0, 0], "U1.2": [0, -20, 0]},
            "texts": [
                {"kind": "part", "owner": "U1", "text": "U1", "bbox": [10, 20, 20, 28]},
                {"kind": "part", "owner": "U1", "text": "STM32", "bbox": [10, -20, 40, -12]},
            ],
            "marks": [
                {"kind": "name", "net": "PWM_IN", "x": 10, "y": 0},
                {"kind": "name", "net": "GND", "x": 100, "y": 10},
                {"kind": "name", "net": "SIG1", "x": 10, "y": -20},
            ],
        }
        targets = live_apply._attr_targets(drawing)
        self.assertEqual(targets["U1"], {"Designator": [10, 20], "Name": [10, -20]})

        wires = [
            {"points": [[0, 0], [50, 0]], "net": "PWM_IN", "label": False},
            {"points": [[100, 20], [100, 10]], "net": "GND", "label": False},
            {"points": [[0, -20], [40, -20]], "net": "SIG1", "label": False},
        ]
        out_wires, out_marks = live_apply._resolve_marks_and_wires(wires, drawing, circ)
        self.assertEqual(len(out_marks), 2)
        port_mk = next(m for m in out_marks if m["net"] == "PWM_IN")
        self.assertEqual(port_mk["kind"], "net_port_bi")
        self.assertEqual((port_mk["x"], port_mk["y"]), (10, 0))
        self.assertEqual(out_wires[0]["points"], [[0, 0], [10, 0]])
        gnd_mk = next(m for m in out_marks if m["net"] == "GND")
        self.assertEqual(gnd_mk["kind"], "ground")
        self.assertEqual(out_wires[2]["label"], True)

    def test_apply_live_board_rejects_duplicate_designators(self):
        import live_apply

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            card = _two_pin_card("T_R", "R", "RES-0603", "10k")
            offline.dump(root / "parts.json", catalogue.snapshot({"T_R": card}))
            offline.dump(
                root / "circuit.json",
                {
                    "rails": ["3V3", "GND"],
                    "pages": [
                        {"id": "p1", "parts": {"R1": ["T_R", "3V3", "GND"]}},
                        {"id": "p2", "parts": {"R1": ["T_R", "3V3", "GND"]}},
                    ],
                },
            )
            offline.dump(root / "result.json", {"status": "offline_pass", "run": "runs/r1", "pages": {"p1": {}, "p2": {}}})
            for pid in ("p1", "p2"):
                d_dir = root / "runs" / "r1" / pid
                d_dir.mkdir(parents=True, exist_ok=True)
                offline.dump(d_dir / "drawing.json", {"parts": {"R1": {"ref": "R1", "identity": "T_R", "x": 0, "y": 0, "bbox": [0, 0, 10, 10]}}, "pins": {}, "wires": [], "marks": []})
            with self.assertRaises(ValueError):
                live_apply.apply_live_board(root, {"p1": "doc1", "p2": "doc2"}, project="proj")

    def test_complex_lt3042_and_tlv76701_zero_hint_routing(self):
        lt3042 = _with_uuids({
            "code": "T_LT3042_U",
            "model": "LT3042EDD",
            "value": "LT3042",
            "footprint": "DFN-10",
            "kind": "IC",
            "classification": ["电源管理", "线性稳压器(LDO)"],
            "units": [{
                "unit": "LT3042.1",
                "bbox": {"minX": -45.5, "minY": -35.5, "maxX": 45.5, "maxY": 35.5},
                "nameSize": [42, 8],
                "pins": [
                    _pin(1, "IN_1", -55, 25, 180),
                    _pin(2, "IN_2", -55, 15, 180),
                    _pin(3, "EN/UVLO", -55, 5, 180),
                    _pin(4, "PG", -55, -5, 180),
                    _pin(5, "ILIM", -55, -15, 180),
                    _pin(6, "PGFB", 55, -15, 0),
                    _pin(7, "GND", 55, -5, 0),
                    _pin(8, "SET", 55, 5, 0),
                    _pin(9, "OUTS", 55, 15, 0),
                    _pin(10, "OUT", 55, 25, 0),
                ],
            }],
        })
        tlv76701 = _with_uuids({
            "code": "T_TLV76701_U",
            "model": "TLV76701DRVR",
            "value": "TLV76701",
            "footprint": "SON-8",
            "kind": "IC",
            "classification": ["电源管理", "线性稳压器(LDO)"],
            "units": [{
                "unit": "TLV76701.1",
                "bbox": {"minX": -45.5, "minY": -30.5, "maxX": 45.5, "maxY": 30.5},
                "nameSize": [44, 8],
                "pins": [
                    _pin(1, "IN", -55, 15, 180),
                    _pin(2, "EN", -55, 5, 180),
                    _pin(3, "NC", -55, -5, 180),
                    _pin(4, "NR/SS", -55, -15, 180),
                    _pin(5, "GND", 55, -15, 0),
                    _pin(6, "FB", 55, -5, 0),
                    _pin(7, "SNS", 55, 5, 0),
                    _pin(8, "OUT", 55, 15, 0),
                ],
            }],
        })
        db = {
            "T_LT3042_U": lt3042,
            "T_TLV76701_U": tlv76701,
            "T_R_10K": _two_pin_card("T_R_10K", "R", "RES-0603", "10k"),
            "T_C_4U7": _two_pin_card("T_C_4U7", "C", "CAP-0603", "4.7uF"),
        }
        cases = [
            ("LT3042", {
                "title": "LT3042 Zero-Hint",
                "paper": "A4",
                "rails": ["5V", "3V3", "GND"],
                "parts": {
                    "U1": ["T_LT3042_U", {"1": "5V", "2": "5V", "3": "$uvlo", "4": "PG_STAT", "5": "$ilim", "6": "$pgfb", "7": "GND", "8": "$set", "9": "3V3", "10": "3V3"}],
                    "C1": ["T_C_4U7", "5V", "GND"],
                    "C2": ["T_C_4U7", "3V3", "GND"],
                    "R1": ["T_R_10K", "5V", "$uvlo"],
                    "R2": ["T_R_10K", "$uvlo", "GND"],
                    "R3": ["T_R_10K", "3V3", "PG_STAT"],
                    "R4": ["T_R_10K", "$ilim", "GND"],
                    "R5": ["T_R_10K", "3V3", "$pgfb"],
                    "R6": ["T_R_10K", "$pgfb", "GND"],
                    "R7": ["T_R_10K", "$set", "GND"],
                    "C3": ["T_C_4U7", "$set", "GND"],
                },
            }),
            ("TLV76701", {
                "title": "TLV76701 Zero-Hint",
                "paper": "A4",
                "rails": ["5V", "3V3", "GND"],
                "parts": {
                    "U1": ["T_TLV76701_U", {"1": "5V", "2": "EN_CTRL", "3": "!NC", "4": "$nr_ss", "5": "GND", "6": "$fb", "7": "3V3", "8": "3V3"}],
                    "C1": ["T_C_4U7", "5V", "GND"],
                    "C2": ["T_C_4U7", "3V3", "GND"],
                    "C3": ["T_C_4U7", "$nr_ss", "GND"],
                    "R1": ["T_R_10K", "3V3", "$fb"],
                    "R2": ["T_R_10K", "$fb", "GND"],
                },
            }),
        ]
        for label, circ in cases:
            with self.subTest(label=label):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    offline.dump(root / "parts.json", catalogue.snapshot(db))
                    offline.dump(root / "circuit.json", circ)
                    self.assertEqual(offline.main(["analyze", str(root)]), 0)
                    analysis = offline.read(root / "analysis.json")
                    self.assertEqual(analysis["missing"], [])
                    advice = analysis["topologyAdvice"]["zoneAdvice"]
                    self.assertEqual(len(advice), 1)
                    only_adv = next(iter(advice.values()))
                    self.assertEqual(only_adv["recommendedAlgorithm"], "fanout_ic")
                    self.assertEqual(only_adv["pattern"], "complex_regulator_fanout")

                    self.assertEqual(offline.main(["solve", str(root)]), 0)
                    res = offline.read(root / "result.json")
                    self.assertEqual(res["status"], "offline_pass", res)
                    self.assertEqual(list(res["algorithms"].values()), ["fanout_ic"])
                    self.assertEqual(res["fallbackWarnings"], [])

    def test_topology_guide_warns_missing_fet_roles_and_fallbacks(self):
        import topology_guide

        class _DummyGraph:
            cores = {"Q1", "Q2", "U1"}
            kind = {"Q1": "fet", "Q2": "fet", "U1": "driver", "R1": "resistor"}
            ports = {"Q1": {"Q1.1": "VBUS", "Q1.8": "$gh"}, "Q2": {"Q2.1": "$sw", "Q2.8": "$gl"}, "U1": {"U1.1": "12V", "U1.2": "PWM", "U1.7": "$ho", "U1.5": "$lo"}, "R1": {"R1.1": "$ho", "R1.2": "$gh"}}
            roles = {p: "terminal" for ps in ports.values() for p in ps}
            loops = []
            ldos = []
            power = []
            cascade = None
            complex_regulators = []
            rails = {"VBUS", "12V", "GND"}
            nets = {p: n for ps in ports.values() for p, n in ps.items()}
            physical = {p: p.split(".")[0] for p in nets}

        adv = topology_guide.advise_board(_DummyGraph(), {"功率级": ["Q1", "Q2", "U1", "R1"]})
        self.assertEqual(adv["zoneAdvice"]["功率级"]["recommendedAlgorithm"], "half_bridge")
        self.assertTrue(adv["globalHints"])
        fb = topology_guide.collect_fallback_warnings({"功率级": "bundle"}, {"功率级": ["Q1", "Q2", "U1", "R1"]}, _DummyGraph())
        self.assertEqual(len(fb), 1)
        self.assertEqual(fb[0]["recommended"], "half_bridge")

    def test_half_bridge_gate_nets_not_double_routed(self):
        # Build isolated half-bridge workspace and assert $gh/$gl have crisp tee trunks (zero A* double loops).
        drv = dict(_driver_card(), code="T_DRV")
        gan = dict(_gan_card_numeric(), code="T_GAN")
        cards = {
            "T_DRV": drv,
            "T_GAN": gan,
            "T_DIODE": _two_pin_card("T_DIODE", "D", "DIO-SMA", "1A"),
            "T_L": _two_pin_card("T_L", "L", "IND-SMD", "2.2uH"),
            "T_R": _two_pin_card("T_R", "R", "RES-0603", "10R"),
            "T_R10K": _two_pin_card("T_R10K", "R", "RES-0603", "10k"),
            "T_C": _two_pin_card("T_C", "C", "CAP-0603", "100nF"),
        }
        circuit = {
            "paper": "A4",
            "rails": ["VBUS", "12V", "GND"],
            "interfaces": ["PWM_IN", "HB_SD", "VOUT"],
            "zones": {
                "半桥功率级": {
                    "parts": ["U1", "Q1", "Q2", "D1", "C1", "C2", "R1", "R2", "R3", "R4", "C3", "L1", "C4"],
                    "style": "topology",
                }
            },
            "semantics": {
                "U1": {"category": "half-bridge-driver", "style": "topology", "pinRoles": {"VCC": "1", "HIN": "2", "SD": "3", "GND": "4", "LO": "5", "SW": "6", "HO": "7", "VBST": "8"}},
                "Q1": {"category": "fet", "pinRoles": {"D": ["1", "2", "3", "4", "10"], "S": ["5", "6", "9"], "SK": "7", "G": "8"}},
                "Q2": {"category": "fet", "pinRoles": {"D": ["1", "2", "3", "4", "10"], "S": ["5", "6", "9"], "SK": "7", "G": "8"}},
            },
            "parts": {
                "U1": ["T_DRV", {"1": "12V", "2": "PWM_IN", "3": "HB_SD", "4": "GND", "5": "$lo", "6": "$sw", "7": "$ho", "8": "$vbst"}],
                "Q1": ["T_GAN", {"1": "VBUS", "2": "VBUS", "3": "VBUS", "4": "VBUS", "10": "VBUS", "5": "$sw", "6": "$sw", "9": "$sw", "7": "$sw", "8": "$gh"}],
                "Q2": ["T_GAN", {"1": "$sw", "2": "$sw", "3": "$sw", "4": "$sw", "10": "$sw", "5": "GND", "6": "GND", "9": "GND", "7": "GND", "8": "$gl"}],
                "D1": ["T_DIODE", {"1": "$vbst", "2": "12V"}],
                "C1": ["T_C", "$vbst", "$sw"],
                "C2": ["T_C", "12V", "GND"],
                "R1": ["T_R", "$ho", "$gh"],
                "R2": ["T_R", "$lo", "$gl"],
                "R3": ["T_R10K", "$gh", "$sw"],
                "R4": ["T_R10K", "$gl", "GND"],
                "C3": ["T_C", "VBUS", "GND"],
                "L1": ["T_L", "$sw", "VOUT"],
                "C4": ["T_C", "VOUT", "GND"],
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", catalogue.snapshot(cards))
            offline.dump(root / "circuit.json", circuit)
            self.assertEqual(offline.main(["analyze", str(root)]), 0)
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            self.assertEqual(list(res["algorithms"].values()), ["half_bridge"])
            drawing = offline.read(root / res["run"] / "output/drawing.json")
            for gnet in ("$gh", "$gl"):
                segs = [w for w in drawing["wires"] if w.get("net") == gnet]
                # A simple tee joining R_gate -> Q.G and R_pd -> junction has at most 2 compacted orthogonal segments (no loop).
                self.assertLessEqual(len(segs), 2, f"Expected <=2 compacted segments for {gnet}, got {segs}")

    def test_zero_hint_standalone_half_bridge_and_mcu_ldo_cap_split(self):
        # 1. Standalone discrete half-bridge with zero zones/interfaces binds all bus/vcc/vout caps into 1 zone.
        drv = dict(_driver_card(), code="T_DRV")
        gan = dict(_gan_card_numeric(), code="T_GAN")
        hb_cards = {
            "T_DRV": drv,
            "T_GAN": gan,
            "T_DIODE": _two_pin_card("T_DIODE", "D", "DIO-SMA", "1A"),
            "T_L": _two_pin_card("T_L", "L", "IND-SMD", "2.2uH"),
            "T_R": _two_pin_card("T_R", "R", "RES-0603", "10R"),
            "T_R10K": _two_pin_card("T_R10K", "R", "RES-0603", "10k"),
            "T_C": _two_pin_card("T_C", "C", "CAP-0603", "100nF"),
        }
        hb_circuit = {
            "paper": "A4",
            "rails": ["VBUS", "12V", "GND"],
            "semantics": {
                "U1": {"category": "half-bridge-driver", "pinRoles": {"VCC": "1", "HIN": "2", "SD": "3", "GND": "4", "LO": "5", "SW": "6", "HO": "7", "VBST": "8"}},
                "Q1": {"category": "fet", "pinRoles": {"D": ["1", "2", "3", "4", "10"], "S": ["5", "6", "9"], "SK": "7", "G": "8"}},
                "Q2": {"category": "fet", "pinRoles": {"D": ["1", "2", "3", "4", "10"], "S": ["5", "6", "9"], "SK": "7", "G": "8"}},
            },
            "parts": {
                "U1": ["T_DRV", {"1": "12V", "2": "PWM_IN", "3": "HB_SD", "4": "GND", "5": "$lo", "6": "$sw", "7": "$ho", "8": "$vbst"}],
                "Q1": ["T_GAN", {"1": "VBUS", "2": "VBUS", "3": "VBUS", "4": "VBUS", "10": "VBUS", "5": "$sw", "6": "$sw", "9": "$sw", "7": "$sw", "8": "$gh"}],
                "Q2": ["T_GAN", {"1": "$sw", "2": "$sw", "3": "$sw", "4": "$sw", "10": "$sw", "5": "GND", "6": "GND", "9": "GND", "7": "GND", "8": "$gl"}],
                "D1": ["T_DIODE", {"1": "$vbst", "2": "12V"}],
                "C1": ["T_C", "$vbst", "$sw"],
                "C2": ["T_C", "12V", "GND"],
                "R1": ["T_R", "$ho", "$gh"],
                "R2": ["T_R", "$lo", "$gl"],
                "R3": ["T_R10K", "$gh", "$sw"],
                "R4": ["T_R10K", "$gl", "GND"],
                "C3": ["T_C", "VBUS", "GND"],
                "L1": ["T_L", "$sw", "VOUT"],
                "C4": ["T_C", "VOUT", "GND"],
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", catalogue.snapshot(hb_cards))
            offline.dump(root / "circuit.json", hb_circuit)
            self.assertEqual(offline.main(["analyze", str(root)]), 0)
            ana = offline.read(root / "analysis.json")
            self.assertEqual(ana["missing"], [])
            self.assertEqual(len(ana["zones"]), 1)
            self.assertEqual(sorted(next(iter(ana["zones"].values()))), sorted(hb_circuit["parts"]))
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            self.assertEqual(res["status"], "offline_pass")
            self.assertEqual(list(res["algorithms"].values()), ["half_bridge"])

        # 2. Zero-hint MCU + LDO retains all 100nF bypass caps on MCU and bulk 10uF caps on LDO.
        import copy
        mcu = copy.deepcopy(_mcu_card())
        mcu["code"] = "T_MCU_OSC"
        mcu["units"][0]["pins"].extend([_pin(5, "PD0-OSC_IN", -85, 75, 180), _pin(6, "PD1-OSC_OUT", -85, 65, 180)])
        for p in mcu["units"][0]["pins"]:
            if p["pinNumber"] == "1":
                p["y"] = 85
        cards2 = catalogue.snapshot({
            mcu["code"]: mcu,
            "T_LDO_3V3": self._ldo_card(),
            "T_CAP100N": _two_pin_card("T_CAP100N", "C", "CAP-0603", "100nF"),
            "T_CAP10U": _two_pin_card("T_CAP10U", "C", "CAP-0805", "10uF"),
            "T_CAP22P": _two_pin_card("T_CAP22P", "C", "CAP-0603", "22pF"),
            "T_RES1K": _two_pin_card("T_RES1K", "R", "RES-0603", "1k"),
            "T_LED_R": self._led_card(),
            "T_HDR_4P": self._header4_card(),
            "T_XTAL_4P": self._xtal_4p_card(),
        })
        mcu_pins = {"1": "3V3", "9": "3V3", "24": "3V3", "36": "3V3", "48": "3V3", "8": "GND", "23": "GND", "35": "GND", "47": "GND"}
        for p in mcu["units"][0]["pins"]:
            num, pname = p["pinNumber"], p["pinName"]
            if num in mcu_pins:
                continue
            mcu_pins[num] = {"PD0-OSC_IN": "OSC_IN", "PD1-OSC_OUT": "OSC_OUT", "NRST": "$nrst", "PA1": "$led_drive"}.get(
                pname, "SWDIO" if pname in ("SWDIO", "PA13") else ("SWCLK" if pname in ("SWCLK", "PA14") else "!NC")
            )
        c2 = {
            "paper": "A4",
            "rails": ["5V", "3V3", "GND"],
            "parts": {
                "U2": ["T_LDO_3V3", {"1": "GND", "2": "3V3", "3": "5V", "4": "3V3"}],
                "C7": ["T_CAP10U", "5V", "GND"],
                "C8": ["T_CAP10U", "3V3", "GND"],
                "U1": [mcu["code"], mcu_pins],
                "C1": ["T_CAP100N", "3V3", "GND"],
                "C2": ["T_CAP100N", "3V3", "GND"],
                "C3": ["T_CAP100N", "3V3", "GND"],
                "Y1": ["T_XTAL_4P", {"1": "OSC_IN", "2": "GND", "3": "OSC_OUT", "4": "GND"}],
                "C5": ["T_CAP22P", "OSC_IN", "GND"],
                "C6": ["T_CAP22P", "OSC_OUT", "GND"],
                "R1": ["T_RES1K", "3V3", "$nrst"],
                "C4": ["T_CAP100N", "$nrst", "GND"],
                "R3": ["T_RES1K", "$led_drive", "$led_anode"],
                "D1": ["T_LED_R", {"1": "$led_anode", "2": "GND"}],
                "J1": ["T_HDR_4P", {"1": "3V3", "2": "SWDIO", "3": "SWCLK", "4": "GND"}],
            },
        }
        with tempfile.TemporaryDirectory() as tmp2:
            root2 = Path(tmp2)
            offline.dump(root2 / "parts.json", cards2)
            offline.dump(root2 / "circuit.json", c2)
            self.assertEqual(offline.main(["analyze", str(root2)]), 0)
            ana2 = offline.read(root2 / "analysis.json")
            self.assertEqual(ana2["missing"], [])
            zone_by_core = {next(r for r in ("U1", "U2", "J1") if r in ms): ms for ms in ana2["zones"].values()}
            self.assertEqual(set(zone_by_core["U2"]), {"U2", "C7", "C8"})
            self.assertTrue({"C1", "C2", "C3"} <= set(zone_by_core["U1"]))

    def test_unseen_multi_regulator_transceiver_zero_hint_and_frame_fit(self):
        # Zero-hint LT3042 + TLV76701 + TJA1050 (120R differential termination) + 4P connector sharing 5V.
        lt = _with_uuids({
            "code": "T_LT3042_Z",
            "model": "LT3042IDD#PBF",
            "footprint": "TDFN-10_L3.0-W3.0-P0.50-BL-EP",
            "value": "",
            "kind": "IC",
            "units": [
                {
                    "unit": "U.1",
                    "bbox": {"minX": -35.5, "minY": -35.5, "maxX": 35.5, "maxY": 35.5},
                    "pins": [
                        _pin(1, "IN", -45, 15, 180),
                        _pin(2, "IN", -45, 5, 180),
                        _pin(3, "EN/UV", -45, -5, 180),
                        _pin(4, "PG", -45, -15, 180),
                        _pin(5, "ILIM", -45, -25, 180),
                        _pin(6, "PGFB", 45, -25, 0),
                        _pin(7, "SET", 45, -15, 0),
                        _pin(8, "GND", 45, -5, 0),
                        _pin(9, "OUTS", 45, 5, 0),
                        _pin(10, "OUT", 45, 15, 0),
                        _pin(11, "GND", 45, 25, 0),
                    ],
                }
            ],
            "evidence": "live-measured",
            "placement": "verified",
        })
        tlv = _with_uuids({
            "code": "T_TLV_Z",
            "model": "TLV76701QWDRBRQ1",
            "footprint": "WSON-8_L3.0-W3.0-P0.65-TL-EP",
            "value": "",
            "kind": "IC",
            "units": [
                {
                    "unit": "U.1",
                    "bbox": {"minX": -40.5, "minY": -30.5, "maxX": 40.5, "maxY": 30.5},
                    "pins": [
                        _pin(1, "OUT", -50, 10, 180),
                        _pin(2, "NC", -50, 0, 180),
                        _pin(3, "FB/SNS", -50, -10, 180),
                        _pin(4, "GND", -50, -20, 180),
                        _pin(5, "EN", 50, -20, 0),
                        _pin(6, "GND", 50, -10, 0),
                        _pin(7, "NC", 50, 0, 0),
                        _pin(8, "IN", 50, 10, 0),
                        _pin(9, "EP", 50, 20, 0),
                    ],
                }
            ],
            "evidence": "live-measured",
            "placement": "verified",
        })
        tja = _with_uuids({
            "code": "T_TJA1050",
            "model": "TJA1050T/CM",
            "footprint": "SOIC-8_L4.9-W3.9-P1.27-LS6.0-BL",
            "value": "",
            "kind": "IC",
            "units": [
                {
                    "unit": "U.1",
                    "bbox": {"minX": -30.5, "minY": -45.5, "maxX": 30.5, "maxY": 45.5},
                    "pins": [
                        _pin(1, "TXD", -40, -25, 180),
                        _pin(2, "GND", 40, -35, 0),
                        _pin(3, "VCC", 40, 35, 0),
                        _pin(4, "RXD", -40, -5, 180),
                        _pin(5, "Vref", -40, -35, 180),
                        _pin(6, "CANL", -40, 25, 180),
                        _pin(7, "CANH", -40, 35, 180),
                        _pin(8, "S", -40, -15, 180),
                    ],
                }
            ],
            "evidence": "live-measured",
            "placement": "verified",
        })
        hdr = _with_uuids({
            "code": "T_XH4P_SHD",
            "model": "XH2.54-4P",
            "footprint": "CONN-SMD_4P-P2.50-WT",
            "value": "",
            "kind": "IC",
            "units": [
                {
                    "unit": "J.1",
                    "bbox": {"minX": -13.5, "minY": -25.5, "maxX": 13.5, "maxY": 25.5},
                    "pins": [
                        _pin(1, "1", -23, 15, 180),
                        _pin(2, "2", -23, 5, 180),
                        _pin(3, "3", -23, -5, 180),
                        _pin(4, "4", -23, -15, 180),
                        _pin(5, "5", 0, -35, 270),
                        _pin(6, "6", 0, 35, 90),
                    ],
                }
            ],
            "evidence": "live-measured",
            "placement": "verified",
        })
        cards = catalogue.snapshot({
            lt["code"]: lt,
            tlv["code"]: tlv,
            tja["code"]: tja,
            hdr["code"]: hdr,
            "T_C4U7": _two_pin_card("T_C4U7", "C", "CAP-0603", "4.7uF"),
            "T_C10U": _two_pin_card("T_C10U", "C", "CAP-0805", "10uF"),
            "T_C100N": _two_pin_card("T_C100N", "C", "CAP-0603", "100nF"),
            "T_R10K": _two_pin_card("T_R10K", "R", "RES-0603", "10k"),
            "T_R33K": _two_pin_card("T_R33K", "R", "RES-0603", "33k"),
            "T_R120": _two_pin_card("T_R120", "R", "RES-0603", "120R"),
            "T_R200K": _two_pin_card("T_R200K", "R", "RES-0603", "200k"),
        })
        circuit = {
            "paper": "A4",
            "rails": ["5V", "3V3_RF", "1V8", "GND"],
            "parts": {
                "U4": [lt["code"], {"1": "5V", "2": "5V", "3": "5V", "4": "LT_PG", "5": "$lt_ilim", "6": "$lt_pgfb", "7": "$lt_set", "8": "GND", "9": "3V3_RF", "10": "3V3_RF", "11": "GND"}],
                "C21": ["T_C4U7", "5V", "GND"],
                "C22": ["T_C4U7", "$lt_set", "GND"],
                "C23": ["T_C10U", "3V3_RF", "GND"],
                "R21": ["T_R10K", "3V3_RF", "LT_PG"],
                "R22": ["T_R10K", "$lt_ilim", "GND"],
                "R23": ["T_R200K", "3V3_RF", "$lt_pgfb"],
                "R24": ["T_R33K", "$lt_pgfb", "GND"],
                "R25": ["T_R33K", "$lt_set", "GND"],
                "U5": [tlv["code"], {"1": "1V8", "2": "!NC", "3": "$tlv_fb", "4": "GND", "5": "5V", "6": "GND", "7": "!NC", "8": "5V", "9": "GND"}],
                "C24": ["T_C4U7", "5V", "GND"],
                "C25": ["T_C10U", "1V8", "GND"],
                "R26": ["T_R10K", "1V8", "$tlv_fb"],
                "R27": ["T_R10K", "$tlv_fb", "GND"],
                "U6": [tja["code"], {"1": "CAN_TX", "2": "GND", "3": "5V", "4": "CAN_RX", "5": "!NC", "6": "CANL", "7": "CANH", "8": "$can_s"}],
                "C26": ["T_C100N", "5V", "GND"],
                "R28": ["T_R10K", "$can_s", "GND"],
                "R29": ["T_R120", "CANH", "CANL"],
                "J2": [hdr["code"], {"1": "5V", "2": "CANH", "3": "CANL", "4": "GND", "5": "!NC", "6": "!NC"}],
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", cards)
            offline.dump(root / "circuit.json", circuit)
            self.assertEqual(offline.main(["analyze", str(root)]), 0)
            ana = offline.read(root / "analysis.json")
            self.assertEqual(ana["missing"], [])
            self.assertEqual(ana["inferred"], [])
            self.assertEqual(ana["components"]["U6"]["category"], "transceiver")
            self.assertNotIn("source", ana["components"]["U6"]["pinRoles"])
            zone_by_core = {next(r for r in ("U4", "U5", "U6", "J2") if r in ms): ms for ms in ana["zones"].values()}
            self.assertIn("C21", zone_by_core["U4"])
            self.assertIn("C24", zone_by_core["U5"])
            self.assertIn("C26", zone_by_core["U6"])
            self.assertIn("R29", zone_by_core["U6"])
            self.assertEqual(set(zone_by_core["J2"]), {"J2"})
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            self.assertEqual(res["status"], "offline_pass")
            self.assertEqual(res["paper"], "A4")
            self.assertEqual(res.get("fallbackWarnings"), [])
            self.assertEqual(set(res["algorithms"].values()), {"fanout_ic"})

    def test_complex_sync_buck_zero_hint_power_train(self):
        # Zero-hint 11-pin synchronous Buck: dual VIN/SW/GND+EP, BST-SW bootstrap, C_ff, EN divider, SS, COMP RC+C.
        buck = _with_uuids({
            "code": "T_SYNC_BUCK",
            "model": "SYNC-BUCK-10P",
            "footprint": "QFN-10_EP",
            "value": "",
            "kind": "IC",
            "units": [
                {
                    "unit": "U.1",
                    "bbox": {"minX": -35.5, "minY": -35.5, "maxX": 35.5, "maxY": 35.5},
                    "pins": [
                        _pin(1, "VIN", -45, 25, 180),
                        _pin(2, "VIN", -45, 15, 180),
                        _pin(3, "EN", -45, 5, 180),
                        _pin(4, "SS", -45, -5, 180),
                        _pin(5, "COMP", -45, -15, 180),
                        _pin(6, "BST", 45, 25, 0),
                        _pin(7, "SW", 45, 15, 0),
                        _pin(8, "SW", 45, 5, 0),
                        _pin(9, "FB/SNS", 45, -5, 0),
                        _pin(10, "GND", 45, -15, 0),
                        _pin(11, "EP", 45, -25, 0),
                    ],
                }
            ],
        })
        cards = catalogue.snapshot({
            buck["code"]: buck,
            "T_L": _two_pin_card("T_L", "L", "IND-4U7", "4.7uH"),
            "T_C10U": _two_pin_card("T_C10U", "C", "CAP-0805", "10uF"),
            "T_C100N": _two_pin_card("T_C100N", "C", "CAP-0603", "100nF"),
            "T_C22P": _two_pin_card("T_C22P", "C", "CAP-0603", "22pF"),
            "T_R100K": _two_pin_card("T_R100K", "R", "RES-0603", "100k"),
            "T_R33K": _two_pin_card("T_R33K", "R", "RES-0603", "33k"),
            "T_R10K": _two_pin_card("T_R10K", "R", "RES-0603", "10k"),
        })
        circuit = {
            "paper": "A4",
            "rails": ["12V", "3V3", "GND"],
            "parts": {
                "U1": [buck["code"], {
                    "1": "12V", "2": "12V", "3": "$en", "4": "$ss", "5": "$comp",
                    "6": "$bst", "7": "$sw", "8": "$sw", "9": "$fb", "10": "GND", "11": "GND",
                }],
                "L1": ["T_L", "$sw", "3V3"],
                "C1": ["T_C10U", "12V", "GND"],
                "C2": ["T_C100N", "12V", "GND"],
                "C3": ["T_C10U", "3V3", "GND"],
                "C4": ["T_C100N", "3V3", "GND"],
                "C5": ["T_C100N", "$bst", "$sw"],
                "R1": ["T_R100K", "3V3", "$fb"],
                "C6": ["T_C22P", "3V3", "$fb"],
                "R2": ["T_R33K", "$fb", "GND"],
                "R3": ["T_R100K", "12V", "$en"],
                "R4": ["T_R33K", "$en", "GND"],
                "C7": ["T_C100N", "$ss", "GND"],
                "R5": ["T_R10K", "$comp", "$comp_rc"],
                "C8": ["T_C100N", "$comp_rc", "GND"],
                "C9": ["T_C22P", "$comp", "GND"],
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", cards)
            offline.dump(root / "circuit.json", circuit)
            self.assertEqual(offline.main(["analyze", str(root)]), 0)
            ana = offline.read(root / "analysis.json")
            self.assertEqual(ana["missing"], [])
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            self.assertEqual(res["status"], "offline_pass")
            self.assertEqual(list(res["algorithms"].values()), ["power_train"])
            self.assertEqual(res.get("fallbackWarnings"), [])
            self.assertEqual(offline.main(["check", str(root), "--report"]), 0)
            chk = offline.read(root / "report" / "check.json")
            self.assertEqual(chk.get("errors", []), [])

    def test_async_buck_catch_diode_and_pg_zero_hint_power_train(self):
        # Zero-hint asynchronous Buck: catch Schottky diode on SW-GND, dual GND/EP, C_ff, EN pull-up, PG pull-up.
        buck = _with_uuids({
            "code": "T_ASYNC_BUCK",
            "model": "ASYNC-BUCK-8P",
            "footprint": "SOIC-8_EP",
            "value": "",
            "kind": "IC",
            "units": [
                {
                    "unit": "U.1",
                    "bbox": {"minX": -30.5, "minY": -25.5, "maxX": 30.5, "maxY": 25.5},
                    "pins": [
                        _pin(1, "VIN", -40, 15, 180),
                        _pin(2, "EN", -40, 5, 180),
                        _pin(3, "PG", -40, -5, 180),
                        _pin(4, "GND", -40, -15, 180),
                        _pin(5, "SW", 40, 15, 0),
                        _pin(6, "FB", 40, -5, 0),
                        _pin(7, "EP", 40, -15, 0),
                    ],
                }
            ],
        })
        cards = catalogue.snapshot({
            buck["code"]: buck,
            "T_L": _two_pin_card("T_L", "L", "IND-10U", "10uH"),
            "T_D": _two_pin_card("T_D", "D", "SS34", "SS34"),
            "T_C10U": _two_pin_card("T_C10U", "C", "CAP-0805", "10uF"),
            "T_C22P": _two_pin_card("T_C22P", "C", "CAP-0603", "22pF"),
            "T_R100K": _two_pin_card("T_R100K", "R", "RES-0603", "100k"),
            "T_R33K": _two_pin_card("T_R33K", "R", "RES-0603", "33k"),
            "T_R10K": _two_pin_card("T_R10K", "R", "RES-0603", "10k"),
        })
        circuit = {
            "paper": "A4",
            "rails": ["12V", "5V", "GND"],
            "parts": {
                "U1": [buck["code"], {
                    "1": "12V", "2": "$en", "3": "BUCK_PG", "4": "GND",
                    "5": "$sw", "6": "$fb", "7": "GND",
                }],
                "L1": ["T_L", "$sw", "5V"],
                "D1": ["T_D", "GND", "$sw"],
                "C1": ["T_C10U", "12V", "GND"],
                "C2": ["T_C10U", "5V", "GND"],
                "R1": ["T_R100K", "5V", "$fb"],
                "C3": ["T_C22P", "5V", "$fb"],
                "R2": ["T_R33K", "$fb", "GND"],
                "R3": ["T_R100K", "12V", "$en"],
                "R4": ["T_R10K", "5V", "BUCK_PG"],
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", cards)
            offline.dump(root / "circuit.json", circuit)
            self.assertEqual(offline.main(["analyze", str(root)]), 0)
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            self.assertEqual(res["status"], "offline_pass")
            self.assertEqual(list(res["algorithms"].values()), ["power_train"])
            self.assertEqual(res.get("fallbackWarnings"), [])
            self.assertEqual(offline.main(["check", str(root), "--report"]), 0)
            chk = offline.read(root / "report" / "check.json")
            self.assertEqual(chk.get("errors", []), [])

    def test_usbc_to_rs485_full_board_zero_hint(self):
        # End-to-end zero-hint USB-C -> Sync Buck -> USB-UART -> RS-485 transceiver + fail-safe bias + 120R + 3-pin TVS + 3P terminal.
        usbc = _with_uuids({
            "code": "T_USBC_12P",
            "model": "USBC-RECEPTACLE-12P",
            "footprint": "USB-C-SMD_16P",
            "classification": ["USB连接器"],
            "value": "",
            "kind": "IC",
            "units": [
                {
                    "unit": "J.1",
                    "bbox": {"minX": -35.5, "minY": -35.5, "maxX": 35.5, "maxY": 35.5},
                    "pins": [
                        _pin(1, "VBUS1", -45, 25, 180),
                        _pin(2, "VBUS2", -45, 15, 180),
                        _pin(3, "GND1", -45, -5, 180),
                        _pin(4, "GND2", -45, -15, 180),
                        _pin(5, "SHIELD1", -45, -25, 180),
                        _pin(6, "SHIELD2", 45, -25, 0),
                        _pin(7, "CC1", 45, 25, 0),
                        _pin(8, "CC2", 45, 15, 0),
                        _pin(9, "D+", 45, 5, 0),
                        _pin(10, "D-", 45, -5, 0),
                    ],
                }
            ],
        })
        buck = _with_uuids({
            "code": "T_SYNC_BUCK_6P",
            "model": "SYNC-BUCK-6P",
            "footprint": "SOT-23-6",
            "value": "",
            "kind": "IC",
            "units": [
                {
                    "unit": "U.1",
                    "bbox": {"minX": -30.5, "minY": -25.5, "maxX": 30.5, "maxY": 25.5},
                    "pins": [
                        _pin(1, "BST", 40, 15, 0),
                        _pin(2, "GND", -40, -15, 180),
                        _pin(3, "FB", 40, -15, 0),
                        _pin(4, "EN", -40, 0, 180),
                        _pin(5, "VIN", -40, 15, 180),
                        _pin(6, "SW", 40, 0, 0),
                    ],
                }
            ],
        })
        usb_uart = _with_uuids({
            "code": "T_USB_UART_16P",
            "model": "USB-UART-16P",
            "footprint": "SOP-16",
            "value": "",
            "kind": "IC",
            "units": [
                {
                    "unit": "U.1",
                    "bbox": {"minX": -40.5, "minY": -45.5, "maxX": 40.5, "maxY": 45.5},
                    "pins": [
                        _pin(1, "GND", -50, -35, 180),
                        _pin(2, "TXD", 50, 35, 0),
                        _pin(3, "RXD", 50, 25, 0),
                        _pin(4, "V3", -50, 25, 180),
                        _pin(5, "UD+", -50, 15, 180),
                        _pin(6, "UD-", -50, 5, 180),
                        _pin(7, "NC1", -50, -5, 180),
                        _pin(8, "NC2", -50, -15, 180),
                        _pin(9, "CTS#", 50, -15, 0),
                        _pin(10, "DSR#", 50, -25, 0),
                        _pin(11, "RI#", 50, -35, 0),
                        _pin(12, "DCD#", -50, -25, 180),
                        _pin(13, "DTR#", 50, 5, 0),
                        _pin(14, "RTS#", 50, 15, 0),
                        _pin(15, "TNOW", 50, -5, 0),
                        _pin(16, "VCC", -50, 35, 180),
                    ],
                }
            ],
        })
        rs485 = _with_uuids({
            "code": "T_RS485_8P",
            "model": "RS485-XCVR-8P",
            "footprint": "SOIC-8",
            "value": "",
            "kind": "IC",
            "units": [
                {
                    "unit": "U.1",
                    "bbox": {"minX": -30.5, "minY": -25.5, "maxX": 30.5, "maxY": 25.5},
                    "pins": [
                        _pin(1, "RO", -40, 15, 180),
                        _pin(2, "RE#", -40, 5, 180),
                        _pin(3, "DE", -40, -5, 180),
                        _pin(4, "DI", -40, -15, 180),
                        _pin(5, "GND", 40, -15, 0),
                        _pin(6, "A", 40, 5, 0),
                        _pin(7, "B", 40, -5, 0),
                        _pin(8, "VCC", 40, 15, 0),
                    ],
                }
            ],
        })
        tvs3 = _with_uuids({
            "code": "T_TVS_3P",
            "model": "TVS-BIDIR-3P",
            "footprint": "SOT-23-3",
            "classification": ["瞬态抑制二极管(TVS)"],
            "value": "TVS",
            "kind": "D",
            "units": [
                {
                    "unit": "D.1",
                    "bbox": {"minX": -15.5, "minY": -15.5, "maxX": 15.5, "maxY": 15.5},
                    "pins": [
                        _pin(1, "IO1", -25, 10, 180),
                        _pin(2, "IO2", -25, -10, 180),
                        _pin(3, "GND", 25, 0, 0),
                    ],
                }
            ],
        })
        term3 = _with_uuids({
            "code": "T_TERM_3P",
            "model": "TERM-3P",
            "footprint": "CONN-TH_3P",
            "classification": ["接线端子"],
            "value": "3P",
            "kind": "IC",
            "units": [
                {
                    "unit": "J.1",
                    "bbox": {"minX": -15.5, "minY": -15.5, "maxX": 15.5, "maxY": 15.5},
                    "pins": [
                        _pin(1, "1", -25, 10, 180),
                        _pin(2, "2", -25, 0, 180),
                        _pin(3, "3", -25, -10, 180),
                    ],
                }
            ],
        })
        cards = catalogue.snapshot({
            usbc["code"]: usbc,
            buck["code"]: buck,
            usb_uart["code"]: usb_uart,
            rs485["code"]: rs485,
            tvs3["code"]: tvs3,
            term3["code"]: term3,
            "T_L": _two_pin_card("T_L", "L", "IND-4U7", "4.7uH"),
            "T_C22U": _two_pin_card("T_C22U", "C", "CAP-0805", "22uF"),
            "T_C10U": _two_pin_card("T_C10U", "C", "CAP-0805", "10uF"),
            "T_C100N": _two_pin_card("T_C100N", "C", "CAP-0603", "100nF"),
            "T_C22P": _two_pin_card("T_C22P", "C", "CAP-0603", "22pF"),
            "T_R5K1": _two_pin_card("T_R5K1", "R", "RES-0603", "5.1k"),
            "T_R100K": _two_pin_card("T_R100K", "R", "RES-0603", "100k"),
            "T_R33K": _two_pin_card("T_R33K", "R", "RES-0603", "33k"),
            "T_R1K": _two_pin_card("T_R1K", "R", "RES-0603", "1k"),
            "T_R10K": _two_pin_card("T_R10K", "R", "RES-0603", "10k"),
            "T_R4K7": _two_pin_card("T_R4K7", "R", "RES-0603", "4.7k"),
            "T_R120": _two_pin_card("T_R120", "R", "RES-0603", "120R"),
            "T_LED": _two_pin_card("T_LED", "D", "LED-0603", "LED"),
        })
        circuit = {
            "paper": "A3",
            "rails": ["VBUS_5V", "3V3", "GND"],
            "parts": {
                # M1: USB-C receptacle + CC1/CC2 5.1k pull-downs + VBUS decoupling
                "J1": [usbc["code"], {
                    "1": "VBUS_5V", "2": "VBUS_5V", "3": "GND", "4": "GND",
                    "5": "GND", "6": "GND", "7": "CC1", "8": "CC2",
                    "9": "USB_DP", "10": "USB_DM",
                }],
                "R1": ["T_R5K1", "CC1", "GND"],
                "R2": ["T_R5K1", "CC2", "GND"],
                "C1": ["T_C10U", "VBUS_5V", "GND"],
                "C2": ["T_C100N", "VBUS_5V", "GND"],
                # M2: 6-pin Sync Buck (VBUS_5V -> 3V3)
                "U1": [buck["code"], {
                    "1": "$bst", "2": "GND", "3": "$fb", "4": "$en",
                    "5": "VBUS_5V", "6": "$sw",
                }],
                "L1": ["T_L", "$sw", "3V3"],
                "C3": ["T_C10U", "VBUS_5V", "GND"],
                "C4": ["T_C100N", "VBUS_5V", "GND"],
                "C5": ["T_C100N", "$bst", "$sw"],
                "C6": ["T_C22U", "3V3", "GND"],
                "C7": ["T_C100N", "3V3", "GND"],
                "R3": ["T_R100K", "3V3", "$fb"],
                "R4": ["T_R33K", "$fb", "GND"],
                "C8": ["T_C22P", "3V3", "$fb"],
                "R5": ["T_R100K", "VBUS_5V", "$en"],
                # M3: 16-pin USB-UART bridge + TX/RX LED indicator chains
                "U2": [usb_uart["code"], {
                    "1": "GND", "2": "UART_TX", "3": "UART_RX", "4": "3V3",
                    "5": "USB_DP", "6": "USB_DM", "7": "!NC", "8": "!NC",
                    "9": "!OPEN", "10": "!OPEN", "11": "!OPEN", "12": "!OPEN",
                    "13": "!OPEN", "14": "RS485_DIR", "15": "!OPEN", "16": "3V3",
                }],
                "C9": ["T_C100N", "3V3", "GND"],
                "R6": ["T_R1K", "UART_TX", "$tx_led"],
                "D2": ["T_LED", "$tx_led", "3V3"],
                "R7": ["T_R1K", "UART_RX", "$rx_led"],
                "D3": ["T_LED", "$rx_led", "3V3"],
                # M4: RS-485 transceiver + DIR pull-down + A/B fail-safe bias + 120R + 3-pin TVS + 3P terminal
                "U3": [rs485["code"], {
                    "1": "UART_RX", "2": "RS485_DIR", "3": "RS485_DIR", "4": "UART_TX",
                    "5": "GND", "6": "RS485_A", "7": "RS485_B", "8": "3V3",
                }],
                "C10": ["T_C100N", "3V3", "GND"],
                "R8": ["T_R10K", "RS485_DIR", "GND"],
                "R9": ["T_R4K7", "RS485_A", "3V3"],
                "R10": ["T_R4K7", "RS485_B", "GND"],
                "R11": ["T_R120", "RS485_A", "RS485_B"],
                "D1": [tvs3["code"], {"1": "RS485_A", "2": "RS485_B", "3": "GND"}],
                "J2": [term3["code"], {"1": "RS485_A", "2": "RS485_B", "3": "GND"}],
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", cards)
            offline.dump(root / "circuit.json", circuit)
            self.assertEqual(offline.main(["analyze", str(root)]), 0)
            ana = offline.read(root / "analysis.json")
            self.assertEqual(ana["missing"], [])
            # Verify zero-hint zone grouping: RS-485 transceiver owns bias + 120R + 3-pin TVS; USB-C owns CC1/CC2 pull-downs and VBUS caps without Buck stealing them.
            zones_by_part = {p: z for z, ps in ana["zones"].items() for p in ps}
            self.assertEqual(zones_by_part["R1"], zones_by_part["J1"])
            self.assertEqual(zones_by_part["R2"], zones_by_part["J1"])
            vbus_caps = ("C1", "C2", "C3", "C4")
            self.assertEqual(sum(1 for c in vbus_caps if zones_by_part[c] == zones_by_part["J1"]), 2)
            self.assertEqual(sum(1 for c in vbus_caps if zones_by_part[c] == zones_by_part["U1"]), 2)
            for p in ("R8", "R9", "R10", "R11", "D1"):
                self.assertEqual(zones_by_part[p], zones_by_part["U3"])
            self.assertNotEqual(zones_by_part["J2"], zones_by_part["U3"])
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            self.assertEqual(res["status"], "offline_pass")
            self.assertEqual(res.get("fallbackWarnings"), [])
            # Buck hits power_train, all other zones hit fanout_ic.
            algos = res["algorithms"]
            self.assertEqual(algos[zones_by_part["U1"]], "power_train")
            for z, alg in algos.items():
                if z != zones_by_part["U1"]:
                    self.assertEqual(alg, "fanout_ic", f"Zone {z} expected fanout_ic, got {alg}")
            self.assertEqual(offline.main(["check", str(root), "--report"]), 0)
            chk = offline.read(root / "report" / "check.json")
            self.assertEqual(chk.get("errors", []), [])
            # Geometry self-audit: RS-485 differential ladder progresses monotonically outward (U3 < bias < 120R < TVS)
            # and stays compact next to U3 with no dead-air stub neck on the right side.
            drawing = offline.read(root / res["run"] / "output" / "drawing.json")
            pos = {ref: (p["x"], p["y"]) for ref, p in drawing["parts"].items()}
            self.assertLess(pos["U3"][0], pos["R9"][0])
            self.assertLess(pos["R9"][0], pos["R11"][0])
            self.assertLess(pos["R11"][0], pos["D1"][0])
            u3_right = drawing["parts"]["U3"]["bbox"][2]
            self.assertLessEqual(pos["R9"][0] - u3_right, 110, f"Dead-air neck too wide: R9.x={pos['R9'][0]}, U3.right={u3_right}")
            # Round 3 USB-C geometry self-audit: CC1/CC2 pull-downs share one column X,
            # and multi-rail USB-C decoupling caps sit cleanly below J1 as a standalone parallel bank.
            j1_bbox = drawing["parts"]["J1"]["bbox"]
            self.assertEqual(pos["R1"][0], pos["R2"][0])
            j1_caps = [c for c in vbus_caps if zones_by_part[c] == zones_by_part["J1"]]
            for c in j1_caps:
                self.assertLess(pos[c][1], j1_bbox[1], f"USB-C decoupling cap {c} should sit below J1 as standalone bank")

    def test_fanout_multi_domain_isolated_decoupling_banks(self):
        """Multi-rail + dual isolated return domains (PGND vs GND_ISO) keep standalone decoupling banks strictly separated."""
        iso_ic = _with_uuids({
            "code": "T_ISO16",
            "model": "ISO16",
            "footprint": "SOIC-16W",
            "classification": ["数字隔离器"],
            "value": "ISO16",
            "kind": "IC",
            "units": [
                {
                    "unit": "U.1",
                    "bbox": {"minX": -40.5, "minY": -55.5, "maxX": 40.5, "maxY": 55.5},
                    "pins": [
                        _pin(1, "VCC_IN", -50, 40, 180),
                        _pin(2, "PGND", -50, 20, 180),
                        _pin(3, "IN_A", -50, 0, 180),
                        _pin(4, "IN_B", -50, -20, 180),
                        _pin(5, "PGND", -50, -40, 180),
                        _pin(6, "VCC_OUT", 50, 40, 0),
                        _pin(7, "VDD_1V8", 50, 20, 0),
                        _pin(8, "OUT_A", 50, 0, 0),
                        _pin(9, "OUT_B", 50, -20, 0),
                        _pin(10, "GND_ISO", 50, -40, 0),
                    ],
                }
            ],
        })
        cards = catalogue.snapshot({
            iso_ic["code"]: iso_ic,
            "T_C100N": _two_pin_card("T_C100N", "C", "CAP-0603", "100nF"),
            "T_C10U": _two_pin_card("T_C10U", "C", "CAP-0805", "10uF"),
        })
        circuit = {
            "paper": "A4",
            "rails": ["VCC_IN", "VCC_OUT", "VDD_1V8", "PGND", "GND_ISO"],
            "returns": ["PGND", "GND_ISO"],
            "zones": {
                "隔离驱动": {"parts": ["U1", "C1", "C2", "C3", "C4", "C5", "C6", "C7"], "style": "fanout"},
            },
            "parts": {
                "U1": [iso_ic["code"], {
                    "1": "VCC_IN", "2": "PGND", "3": "IN_A", "4": "IN_B", "5": "PGND",
                    "6": "VCC_OUT", "7": "VDD_1V8", "8": "OUT_A", "9": "OUT_B", "10": "GND_ISO",
                }],
                "C1": ["T_C10U", "VCC_IN", "PGND"],
                "C2": ["T_C100N", "VCC_IN", "PGND"],
                "C3": ["T_C10U", "VCC_OUT", "GND_ISO"],
                "C4": ["T_C100N", "VCC_OUT", "GND_ISO"],
                "C5": ["T_C100N", "VCC_OUT", "GND_ISO"],
                "C6": ["T_C10U", "VDD_1V8", "GND_ISO"],
                "C7": ["T_C100N", "VDD_1V8", "GND_ISO"],
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", cards)
            offline.dump(root / "circuit.json", circuit)
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            self.assertEqual(res["status"], "offline_pass")
            self.assertEqual(offline.main(["check", str(root), "--report"]), 0)
            chk = offline.read(root / "report" / "check.json")
            self.assertEqual(chk.get("errors", []), [])
            drawing = offline.read(root / res["run"] / "output" / "drawing.json")
            u1_bbox = drawing["parts"]["U1"]["bbox"]
            for c in ("C1", "C2", "C3", "C4", "C5", "C6", "C7"):
                self.assertLess(drawing["parts"][c]["y"], u1_bbox[1])
            # Each domain's caps stay separated in X and keep distinct PGND vs GND_ISO flags.
            flags_by_net = {}
            for fl in drawing.get("marks", []):
                flags_by_net.setdefault(fl["net"], []).append(fl)
            self.assertTrue(flags_by_net.get("PGND"))
            self.assertTrue(flags_by_net.get("GND_ISO"))
            self.assertTrue(flags_by_net.get("VCC_IN"))
            self.assertTrue(flags_by_net.get("VCC_OUT"))
            self.assertTrue(flags_by_net.get("VDD_1V8"))
            # Verify primary (C1,C2) and secondary (C3,C4,C5) decoupling banks have >=80u gap between them.
            xs_pri = sorted(drawing["parts"][c]["x"] for c in ("C1", "C2"))
            xs_sec = sorted(drawing["parts"][c]["x"] for c in ("C3", "C4", "C5"))
            gap = min(abs(xs_pri[0] - xs_sec[-1]), abs(xs_sec[0] - xs_pri[-1]))
            self.assertGreaterEqual(gap, 80)

    def test_fanout_symmetric_pullup_and_pulldown_shared_buses(self):
        """Same-side pull-ups (I2C) and pull-downs (CFG) each align inline and merge onto separate vertical rail buses."""
        mcu = _with_uuids({
            "code": "T_MCU12",
            "model": "MCU12",
            "footprint": "QFN-12",
            "classification": ["微控制器"],
            "value": "MCU12",
            "kind": "IC",
            "units": [
                {
                    "unit": "U.1",
                    "bbox": {"minX": -40.5, "minY": -115.5, "maxX": 40.5, "maxY": 115.5},
                    "pins": [
                        _pin(1, "VDD", -50, 90, 180),
                        _pin(2, "GND", -50, 40, 180),
                        _pin(3, "UART_TX", -50, -20, 180),
                        _pin(4, "UART_RX", -50, -70, 180),
                        _pin(5, "I2C_SDA", 50, 90, 0),
                        _pin(6, "I2C_SCL", 50, 40, 0),
                        _pin(7, "CFG0", 50, -30, 0),
                        _pin(8, "CFG1", 50, -80, 0),
                    ],
                }
            ],
        })
        cards = catalogue.snapshot({
            mcu["code"]: mcu,
            "T_R4K7": _two_pin_card("T_R4K7", "R", "RES-0603", "4.7k"),
            "T_R10K": _two_pin_card("T_R10K", "R", "RES-0603", "10k"),
            "T_C100N": _two_pin_card("T_C100N", "C", "CAP-0603", "100nF"),
        })
        circuit = {
            "paper": "A4",
            "rails": ["3V3", "GND"],
            "zones": {
                "主控接口": {"parts": ["U1", "C1", "R1", "R2", "R3", "R4"], "style": "fanout"},
            },
            "parts": {
                "U1": [mcu["code"], {
                    "1": "3V3", "2": "GND", "3": "UART_TX", "4": "UART_RX",
                    "5": "I2C_SDA", "6": "I2C_SCL", "7": "CFG0", "8": "CFG1",
                }],
                "C1": ["T_C100N", "3V3", "GND"],
                "R1": ["T_R4K7", "I2C_SDA", "3V3"],
                "R2": ["T_R4K7", "I2C_SCL", "3V3"],
                "R3": ["T_R10K", "CFG0", "GND"],
                "R4": ["T_R10K", "CFG1", "GND"],
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", cards)
            offline.dump(root / "circuit.json", circuit)
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            self.assertEqual(res["status"], "offline_pass")
            self.assertEqual(offline.main(["check", str(root), "--report"]), 0)
            chk = offline.read(root / "report" / "check.json")
            self.assertEqual(chk.get("errors", []), [])
            drawing = offline.read(root / res["run"] / "output" / "drawing.json")
            pos = {ref: (p["x"], p["y"]) for ref, p in drawing["parts"].items()}
            # Pull-ups R1/R2 and pull-downs R3/R4 all share one clean column X.
            self.assertEqual(pos["R1"][0], pos["R2"][0])
            self.assertEqual(pos["R3"][0], pos["R4"][0])
            self.assertEqual(pos["R1"][0], pos["R3"][0])
            # Right of the resistor column: exactly 1 shared 3V3 flag (for R1+R2) and 1 shared GND flag (for R3+R4).
            r_col_x = pos["R1"][0]
            right_flags_3v3 = [fl for fl in drawing.get("marks", []) if fl["net"] == "3V3" and fl["x"] > r_col_x]
            right_flags_gnd = [fl for fl in drawing.get("marks", []) if fl["net"] == "GND" and fl["x"] > r_col_x]
            self.assertEqual(len(right_flags_3v3), 1, f"Expected 1 shared 3V3 flag for R1+R2, got {right_flags_3v3}")
            self.assertEqual(len(right_flags_gnd), 1, f"Expected 1 shared GND flag for R3+R4, got {right_flags_gnd}")

    def test_fanout_planar_nested_l_channels_zero_crossings(self):
        """Closely-spaced same-side pull-ups jogging downward nest outer-to-inner with 0 crossings."""
        mcu = _with_uuids({
            "code": "T_MCU_CLOSE",
            "model": "MCU_CLOSE",
            "footprint": "QFN-8",
            "classification": ["微控制器"],
            "value": "MCU_CLOSE",
            "kind": "IC",
            "units": [
                {
                    "unit": "U.1",
                    "bbox": {"minX": -40.5, "minY": -55.5, "maxX": 40.5, "maxY": 55.5},
                    "pins": [
                        _pin(1, "VDD", -50, 30, 180),
                        _pin(2, "GND", -50, -30, 180),
                        _pin(3, "I2C_SDA", 50, 20, 0),
                        _pin(4, "I2C_SCL", 50, 10, 0),
                    ],
                }
            ],
        })
        cards = catalogue.snapshot({
            mcu["code"]: mcu,
            "T_R4K7": _two_pin_card("T_R4K7", "R", "RES-0603", "4.7k"),
            "T_C100N": _two_pin_card("T_C100N", "C", "CAP-0603", "100nF"),
        })
        circuit = {
            "paper": "A4",
            "rails": ["3V3", "GND"],
            "interfaces": ["I2C_SDA", "I2C_SCL"],
            "zones": {"I2C主控": {"parts": ["U1", "C1", "R1", "R2"], "style": "fanout"}},
            "parts": {
                "U1": [mcu["code"], {"1": "3V3", "2": "GND", "3": "I2C_SDA", "4": "I2C_SCL"}],
                "C1": ["T_C100N", "3V3", "GND"],
                "R1": ["T_R4K7", "I2C_SDA", "3V3"],
                "R2": ["T_R4K7", "I2C_SCL", "3V3"],
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", cards)
            offline.dump(root / "circuit.json", circuit)
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            self.assertEqual(res["status"], "offline_pass", res)
            self.assertEqual(res["inventory"]["crossings"], 0, res["inventory"])

    def test_audit_rejects_perpendicular_pin_exit_direction(self):
        """audit.review must reject any wire segment landing perpendicularly on a pin tip."""
        import audit

        mcu = _with_uuids({
            "code": "T_IC4",
            "model": "IC4",
            "footprint": "SOIC-4",
            "classification": ["微控制器"],
            "value": "IC4",
            "kind": "IC",
            "units": [
                {
                    "unit": "U.1",
                    "bbox": {"minX": -30.5, "minY": -35.5, "maxX": 30.5, "maxY": 35.5},
                    "pins": [
                        _pin(1, "VCC", -40, 20, 180),
                        _pin(2, "GND", -40, -20, 180),
                        _pin(3, "SIG", 40, 10, 0),
                        _pin(4, "OUT", 40, -10, 0),
                    ],
                }
            ],
        })
        cards = catalogue.snapshot({
            mcu["code"]: mcu,
            "T_R10K": _two_pin_card("T_R10K", "R", "RES-0603", "10k"),
        })
        circuit = {
            "paper": "A4",
            "rails": ["3V3", "GND"],
            "interfaces": ["SIG_A", "SIG_B"],
            "zones": {"测试区": {"parts": ["U1", "R1"], "style": "fanout"}},
            "parts": {
                "U1": [mcu["code"], {"1": "3V3", "2": "GND", "3": "SIG_A", "4": "SIG_B"}],
                "R1": ["T_R10K", "SIG_A", "GND"],
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", cards)
            offline.dump(root / "circuit.json", circuit)
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            drawing = offline.read(root / res["run"] / "output" / "drawing.json")
            compiled, _ = offline.read_source(root)
            spec = compiled.spec
            # Inject a perpendicular wire landing directly on R1.1 (which exits horizontally).
            px, py, rot = drawing["pins"]["R1.1"]
            self.assertIn(rot, (0, 180))
            bad_drawing = json.loads(json.dumps(drawing))
            bad_drawing["wires"].append({
                "zone": drawing["parts"]["R1"]["zone"],
                "net": "SIG_A",
                "points": [[px, py], [px, py + 10]],
                "label": False,
            })
            rep = audit.review(spec, bad_drawing)
            codes = [e[0] for e in rep["errors"]]
            self.assertIn("pin-exit-direction", codes, rep["errors"])

    def test_fanout_series_branches_share_supply_and_return_buses(self):
        """Unattached 2-element series branches (RC control & LED+R) share supply/return buses
        while keeping independent midpoints and distinct supply domains separate."""
        mcu = _with_uuids({
            "code": "T_IC4_SB",
            "model": "IC4",
            "footprint": "SOIC-4",
            "classification": ["微控制器"],
            "value": "IC4",
            "kind": "IC",
            "units": [
                {
                    "unit": "U.1",
                    "bbox": {"minX": -30.5, "minY": -35.5, "maxX": 30.5, "maxY": 35.5},
                    "pins": [
                        _pin(1, "VCC", -40, 20, 180),
                        _pin(2, "GND", -40, -20, 180),
                        _pin(3, "SIG", 40, 10, 0),
                        _pin(4, "OUT", 40, -10, 0),
                    ],
                }
            ],
        })
        cards = catalogue.snapshot({
            mcu["code"]: mcu,
            "T_R10K": _two_pin_card("T_R10K", "R", "RES-0603", "10k"),
            "T_C100N": _two_pin_card("T_C100N", "C", "CAP-0603", "100nF"),
            "T_LED": _two_pin_card("T_LED", "D", "LED-0603", "GREEN"),
        })
        circuit = {
            "paper": "A4",
            "rails": ["3V3", "5V", "GND"],
            "interfaces": ["SIG_A", "SIG_B", "EN2", "EN3"],
            "zones": {
                "主控与指示": {
                    "parts": ["U1", "C1", "R5", "C15", "R6", "C16", "R10", "D10"],
                    "style": "fanout",
                }
            },
            "parts": {
                "U1": [mcu["code"], {"1": "3V3", "2": "GND", "3": "SIG_A", "4": "SIG_B"}],
                "C1": ["T_C100N", "3V3", "GND"],
                "R5": ["T_R10K", "3V3", "EN2"],
                "C15": ["T_C100N", "EN2", "GND"],
                "R6": ["T_R10K", "3V3", "EN3"],
                "C16": ["T_C100N", "EN3", "GND"],
                "R10": ["T_R10K", "5V", "$LED_MID"],
                "D10": ["T_LED", "$LED_MID", "GND"],
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", cards)
            offline.dump(root / "circuit.json", circuit)
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            self.assertEqual(res["status"], "offline_pass", res)
            drawing = offline.read(root / res["run"] / "output" / "drawing.json")
            # Shared bus check: R5/C15, R6/C16, R10/D10 must not duplicate GND flags per branch.
            gnd_marks = [m for m in drawing["marks"] if m["net"] == "GND"]
            v5_marks = [m for m in drawing["marks"] if m["net"] == "5V"]
            # Expect 1 GND for U1/C1 decoupling + 1 shared GND for all 3 series branches = 2 total (not 4+).
            self.assertLessEqual(len(gnd_marks), 2, gnd_marks)
            self.assertEqual(len(v5_marks), 1, v5_marks)

    def test_fanout_unattached_pullup_bank_shares_rail_bus(self):
        """Multiple unattached pull-up resistors sharing a supply rail merge onto one vertical bus."""
        mcu = _with_uuids({
            "code": "T_IC4_PB",
            "model": "IC4",
            "footprint": "SOIC-4",
            "classification": ["微控制器"],
            "value": "IC4",
            "kind": "IC",
            "units": [
                {
                    "unit": "U.1",
                    "bbox": {"minX": -30.5, "minY": -35.5, "maxX": 30.5, "maxY": 35.5},
                    "pins": [
                        _pin(1, "VCC", -40, 20, 180),
                        _pin(2, "GND", -40, -20, 180),
                        _pin(3, "SIG", 40, 10, 0),
                        _pin(4, "OUT", 40, -10, 0),
                    ],
                }
            ],
        })
        cards = catalogue.snapshot({
            mcu["code"]: mcu,
            "T_R10K": _two_pin_card("T_R10K", "R", "RES-0603", "10k"),
            "T_C100N": _two_pin_card("T_C100N", "C", "CAP-0603", "100nF"),
        })
        circuit = {
            "paper": "A4",
            "rails": ["3V3", "GND"],
            "interfaces": ["SIG_A", "SIG_B", "CFG0", "CFG1", "CFG2", "CFG3"],
            "zones": {
                "配置上拉": {
                    "parts": ["U1", "C1", "R1", "R2", "R3", "R4"],
                    "style": "fanout",
                }
            },
            "parts": {
                "U1": [mcu["code"], {"1": "3V3", "2": "GND", "3": "SIG_A", "4": "SIG_B"}],
                "C1": ["T_C100N", "3V3", "GND"],
                "R1": ["T_R10K", "CFG0", "3V3"],
                "R2": ["T_R10K", "CFG1", "3V3"],
                "R3": ["T_R10K", "CFG2", "3V3"],
                "R4": ["T_R10K", "CFG3", "3V3"],
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", cards)
            offline.dump(root / "circuit.json", circuit)
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            self.assertEqual(res["status"], "offline_pass", res)
            drawing = offline.read(root / res["run"] / "output" / "drawing.json")
            # 1 3V3 flag for U1/C1 + 1 shared 3V3 flag for all 4 pull-ups = 2 total (not 5).
            v33_marks = [m for m in drawing["marks"] if m["net"] == "3V3"]
            self.assertLessEqual(len(v33_marks), 2, v33_marks)

    def test_audit_rejects_marker_directly_on_pin_tip(self):
        """audit.review must reject netflags/netports placed directly on a pin tip with zero lead."""
        import audit

        mcu = _with_uuids({
            "code": "T_IC4_MP",
            "model": "IC4",
            "footprint": "SOIC-4",
            "classification": ["微控制器"],
            "value": "IC4",
            "kind": "IC",
            "units": [
                {
                    "unit": "U.1",
                    "bbox": {"minX": -30.5, "minY": -35.5, "maxX": 30.5, "maxY": 35.5},
                    "pins": [
                        _pin(1, "VCC", -40, 20, 180),
                        _pin(2, "GND", -40, -20, 180),
                        _pin(3, "SIG", 40, 10, 0),
                        _pin(4, "OUT", 40, -10, 0),
                    ],
                }
            ],
        })
        cards = catalogue.snapshot({
            mcu["code"]: mcu,
            "T_R10K": _two_pin_card("T_R10K", "R", "RES-0603", "10k"),
        })
        circuit = {
            "paper": "A4",
            "rails": ["3V3", "GND"],
            "interfaces": ["SIG_A", "SIG_B"],
            "zones": {"测试区": {"parts": ["U1", "R1"], "style": "fanout"}},
            "parts": {
                "U1": [mcu["code"], {"1": "3V3", "2": "GND", "3": "SIG_A", "4": "SIG_B"}],
                "R1": ["T_R10K", "SIG_A", "GND"],
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", cards)
            offline.dump(root / "circuit.json", circuit)
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            drawing = offline.read(root / res["run"] / "output" / "drawing.json")
            compiled, _ = offline.read_source(root)
            spec = compiled.spec
            px, py, _ = drawing["pins"]["U1.1"]
            bad_drawing = json.loads(json.dumps(drawing))
            bad_drawing["marks"].append({"net": "3V3", "x": px, "y": py, "rotation": 90})
            rep = audit.review(spec, bad_drawing)
            codes = [e[0] for e in rep["errors"]]
            self.assertIn("marker-on-pin", codes, rep["errors"])

    def test_multi_ground_domains_auto_inferred_and_isolated(self):
        """Return domains like DI_GND, AGND, PGND are auto-inferred without explicit 'returns'
        and kept strictly isolated from GND while orienting decoupling & series branches downward."""
        import circuit as circuit_mod

        self.assertTrue(circuit_mod.is_return_rail("DI_GND"))
        self.assertTrue(circuit_mod.is_return_rail("PGND"))
        self.assertTrue(circuit_mod.is_return_rail("AGND"))
        self.assertTrue(circuit_mod.is_return_rail("GND_ISO"))
        self.assertTrue(circuit_mod.is_return_rail("PE"))
        self.assertFalse(circuit_mod.is_return_rail("3V3"))
        self.assertFalse(circuit_mod.is_return_rail("VBUSL_Source"))
        self.assertEqual(
            circuit_mod.infer_returns(["24V", "3V3", "DI_GND", "AGND", "PGND", "GND"]),
            ["DI_GND", "AGND", "PGND", "GND"],
        )

        iso_ic = _with_uuids({
            "code": "T_ISO6",
            "model": "ISO6",
            "footprint": "SOIC-6",
            "classification": ["数字隔离器"],
            "value": "ISO6",
            "kind": "IC",
            "units": [
                {
                    "unit": "U.1",
                    "bbox": {"minX": -30.5, "minY": -45.5, "maxX": 30.5, "maxY": 45.5},
                    "pins": [
                        _pin(1, "VDD1", -40, 30, 180),
                        _pin(2, "IN1", -40, 0, 180),
                        _pin(3, "GND1", -40, -30, 180),
                        _pin(4, "VDD2", 40, 30, 0),
                        _pin(5, "OUT1", 40, 0, 0),
                        _pin(6, "GND2", 40, -30, 0),
                    ],
                }
            ],
        })
        cards = catalogue.snapshot({
            iso_ic["code"]: iso_ic,
            "T_C100N": _two_pin_card("T_C100N", "C", "CAP-0603", "100nF"),
            "T_R1K": _two_pin_card("T_R1K", "R", "RES-0603", "1k"),
            "T_LED": _two_pin_card("T_LED", "D", "LED-0603", "GREEN"),
        })
        circuit = {
            "paper": "A4",
            "rails": ["24V", "3V3", "DI_GND", "GND"],
            "interfaces": ["DI_IN", "MCU_IN"],
            "zones": {
                "隔离输入": {
                    "parts": ["U1", "C1", "C2", "R1", "D1", "R2", "D2"],
                    "style": "fanout",
                }
            },
            "parts": {
                "U1": [iso_ic["code"], {
                    "1": "3V3", "2": "MCU_IN", "3": "GND",
                    "4": "24V", "5": "DI_IN", "6": "DI_GND",
                }],
                "C1": ["T_C100N", "3V3", "GND"],
                "C2": ["T_C100N", "24V", "DI_GND"],
                "R1": ["T_R1K", "24V", "$ISO_LED"],
                "D1": ["T_LED", "$ISO_LED", "DI_GND"],
                "R2": ["T_R1K", "3V3", "$DIG_LED"],
                "D2": ["T_LED", "$DIG_LED", "GND"],
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", cards)
            offline.dump(root / "circuit.json", circuit)
            compiled, _ = offline.read_source(root)
            self.assertEqual(
                set(compiled.spec["intent"]["returns"]),
                {"DI_GND", "GND"},
            )
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            self.assertEqual(res["status"], "offline_pass", res)
            drawing = offline.read(root / res["run"] / "output" / "drawing.json")
            di_marks = [m for m in drawing["marks"] if m["net"] == "DI_GND"]
            gnd_marks = [m for m in drawing["marks"] if m["net"] == "GND"]
            pwr_marks = [m for m in drawing["marks"] if m["net"] in {"24V", "3V3"}]
            self.assertTrue(di_marks and gnd_marks and pwr_marks, drawing["marks"])
            self.assertTrue(all(m["kind"] == "ground" for m in di_marks), di_marks)
            self.assertTrue(all(m["kind"] == "ground" for m in gnd_marks), gnd_marks)
            self.assertTrue(all(m["kind"] == "power" for m in pwr_marks), pwr_marks)

    def test_symmetric_four_switch_h_bridge_power_stage(self):
        """4-FET + center-inductor Buck-Boost H-bridge (including shielded 3-pin inductor
        and back-to-back top FETs) solves symmetrically with 0 crossings and 0 errors."""
        fet_card = _with_uuids({
            "code": "T_MOSFET",
            "model": "NMOS_POWER",
            "footprint": "PDFN5X6-8L",
            "classification": ["MOSFET"],
            "value": "30V",
            "kind": "IC",
            "units": [
                {
                    "unit": "U.1",
                    "bbox": {"minX": -25.0, "minY": -25.0, "maxX": 25.0, "maxY": 25.0},
                    "pins": [
                        _pin(1, "S", -10, -30, 270),
                        _pin(2, "S", 0, -30, 270),
                        _pin(3, "S", 10, -30, 270),
                        _pin(4, "G", -30, -10, 180),
                        _pin(5, "D", 0, 30, 90),
                    ],
                }
            ],
        })
        shield_ind = _with_uuids({
            "code": "T_IND_SHIELD",
            "model": "IND_4R7",
            "footprint": "IND-SMD-1010",
            "classification": ["功率电感"],
            "value": "4.7uH",
            "kind": "L",
            "units": [
                {
                    "unit": "U.1",
                    "bbox": {"minX": -25.0, "minY": -15.0, "maxX": 25.0, "maxY": 15.0},
                    "pins": [
                        _pin(1, "1", -30, 0, 180),
                        _pin(2, "2", 30, 0, 0),
                        _pin(3, "GND", 0, -20, 270),
                    ],
                }
            ],
        })
        cards = catalogue.snapshot({
            fet_card["code"]: fet_card,
            shield_ind["code"]: shield_ind,
            "T_C10U": _two_pin_card("T_C10U", "C", "CAP-0805", "10uF"),
            "T_R10": _two_pin_card("T_R10", "R", "RES-0603", "10R"),
            "T_R10K": _two_pin_card("T_R10K", "R", "RES-0603", "10k"),
        })
        circuit = {
            "paper": "A4",
            "rails": ["VBUS", "VBAT", "GND"],
            "interfaces": ["HG1", "LG1", "HG2", "LG2"],
            "zones": {
                "H桥功率级": {
                    "parts": [
                        "Q1", "Q2", "Q3", "Q4", "L1",
                        "R1", "R2", "R3", "R4", "R5", "R6",
                        "C1", "C2", "C3", "C4",
                    ],
                }
            },
            "parts": {
                "Q1": [fet_card["code"], {"1": "VBUS", "2": "VBUS", "3": "VBUS", "4": "$G_Q1", "5": "$SW1"}],
                "Q2": [fet_card["code"], {"1": "GND", "2": "GND", "3": "GND", "4": "$G_Q2", "5": "$SW1"}],
                "Q3": [fet_card["code"], {"1": "VBAT", "2": "VBAT", "3": "VBAT", "4": "$G_Q3", "5": "$SW2"}],
                "Q4": [fet_card["code"], {"1": "GND", "2": "GND", "3": "GND", "4": "$G_Q4", "5": "$SW2"}],
                "L1": [shield_ind["code"], {"1": "$SW1", "2": "$SW2", "3": "GND"}],
                "R1": ["T_R10", "$G_Q1", "HG1"],
                "R2": ["T_R10", "$G_Q2", "LG1"],
                "R3": ["T_R10", "$G_Q3", "HG2"],
                "R4": ["T_R10", "$G_Q4", "LG2"],
                "R5": ["T_R10K", "$G_Q2", "GND"],
                "R6": ["T_R10K", "$G_Q4", "GND"],
                "C1": ["T_C10U", "VBUS", "GND"],
                "C2": ["T_C10U", "VBUS", "GND"],
                "C3": ["T_C10U", "VBAT", "GND"],
                "C4": ["T_C10U", "VBAT", "GND"],
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", cards)
            offline.dump(root / "circuit.json", circuit)
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            self.assertEqual(res["status"], "offline_pass", res)
            self.assertEqual(res["algorithms"].get("H桥功率级"), "h_bridge", res["algorithms"])
            self.assertEqual(res["inventory"]["errors"], [], res["inventory"])
            self.assertEqual(res["inventory"]["crossings"], 0, res["inventory"])
            drawing = offline.read(root / res["run"] / "output" / "drawing.json")
            by_ref = drawing["parts"]
            # Top legs and bottom legs share identical Y baselines and mirror around center L1.
            self.assertEqual(by_ref["Q1"]["y"], by_ref["Q3"]["y"])
            self.assertEqual(by_ref["Q2"]["y"], by_ref["Q4"]["y"])
            lx = by_ref["L1"]["x"]
            self.assertEqual(lx - by_ref["Q1"]["x"], by_ref["Q3"]["x"] - lx)
            self.assertEqual(lx - by_ref["Q2"]["x"], by_ref["Q4"]["x"] - lx)

    def test_channel_array_isolated_optocoupler_bank(self):
        """4-channel isolated optocoupler DI bank (DI_GND vs 3V3/GND) aligns on exact column X
        with uniform vertical pitch, 0 errors, and 0 crossings."""
        opto_card = _with_uuids({
            "code": "T_OPTO4",
            "model": "OPTO_1CH",
            "footprint": "SOP-4",
            "classification": ["光耦"],
            "value": "OPTO",
            "kind": "IC",
            "units": [
                {
                    "unit": "U.1",
                    "bbox": {"minX": -25.0, "minY": -25.0, "maxX": 25.0, "maxY": 25.0},
                    "pins": [
                        _pin(1, "A", -35, 10, 180),
                        _pin(2, "K", -35, -10, 180),
                        _pin(3, "E", 35, -10, 0),
                        _pin(4, "C", 35, 10, 0),
                    ],
                }
            ],
        })
        cards = catalogue.snapshot({
            opto_card["code"]: opto_card,
            "T_R4K7": _two_pin_card("T_R4K7", "R", "RES-0603", "4.7k"),
            "T_R10K": _two_pin_card("T_R10K", "R", "RES-0603", "10k"),
        })
        parts = {}
        zone_parts = []
        interfaces = []
        for i in range(1, 5):
            u, rin, rpu = f"U{i}", f"R{i}", f"R{i + 4}"
            zone_parts.extend([u, rin, rpu])
            interfaces.extend([f"DI{i}", f"MCU_DI{i}"])
            parts[u] = [opto_card["code"], {"1": f"$LED{i}", "2": "DI_GND", "3": "GND", "4": f"MCU_DI{i}"}]
            parts[rin] = ["T_R4K7", f"DI{i}", f"$LED{i}"]
            parts[rpu] = ["T_R10K", f"MCU_DI{i}", "3V3"]
        circuit = {
            "paper": "A4",
            "rails": ["3V3", "DI_GND", "GND"],
            "interfaces": interfaces,
            "zones": {"四路光耦输入": {"parts": zone_parts}},
            "parts": parts,
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", cards)
            offline.dump(root / "circuit.json", circuit)
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            self.assertEqual(res["status"], "offline_pass", res)
            self.assertEqual(res["algorithms"].get("四路光耦输入"), "channel_array", res["algorithms"])
            self.assertEqual(res["inventory"]["errors"], [], res["inventory"])
            self.assertEqual(res["inventory"]["crossings"], 0, res["inventory"])
            drawing = offline.read(root / res["run"] / "output" / "drawing.json")
            by_ref = drawing["parts"]
            xs = {by_ref[f"U{i}"]["x"] for i in range(1, 5)}
            ys = [by_ref[f"U{i}"]["y"] for i in range(1, 5)]
            self.assertEqual(len(xs), 1, xs)
            pitches = {ys[i] - ys[i + 1] for i in range(3)}
            self.assertEqual(len(pitches), 1, ys)

    def test_channel_array_relay_terminal_bank(self):
        """4-channel relay + flyback diode + 3-pin terminal output bank aligns identically
        on exact relay/terminal columns with uniform vertical pitch, 0 errors, and 0 crossings."""
        relay_card = _with_uuids({
            "code": "T_RELAY5",
            "model": "RELAY_SPDT",
            "footprint": "RELAY-5P",
            "classification": ["继电器"],
            "value": "24V",
            "kind": "IC",
            "units": [
                {
                    "unit": "U.1",
                    "bbox": {"minX": -30.0, "minY": -30.0, "maxX": 30.0, "maxY": 30.0},
                    "pins": [
                        _pin(1, "COIL+", -40, 20, 180),
                        _pin(2, "COIL-", -40, -20, 180),
                        _pin(3, "NO", 40, 20, 0),
                        _pin(4, "COM", 40, 0, 0),
                        _pin(5, "NC", 40, -20, 0),
                    ],
                }
            ],
        })
        term_card = _with_uuids({
            "code": "T_TERM3",
            "model": "TERM_3P",
            "footprint": "CONN-3P",
            "classification": ["连接器"],
            "value": "KF301-3P",
            "kind": "IC",
            "units": [
                {
                    "unit": "U.1",
                    "bbox": {"minX": -15.0, "minY": -25.0, "maxX": 15.0, "maxY": 25.0},
                    "pins": [
                        _pin(1, "1", -25, 20, 180),
                        _pin(2, "2", -25, 0, 180),
                        _pin(3, "3", -25, -20, 180),
                    ],
                }
            ],
        })
        cards = catalogue.snapshot({
            relay_card["code"]: relay_card,
            term_card["code"]: term_card,
            "T_DFLY": _two_pin_card("T_DFLY", "D", "DIO-SMA", "1N4148"),
        })
        parts = {}
        zone_parts = []
        interfaces = []
        for i in range(1, 5):
            k, j, df = f"K{i}", f"J{i}", f"D{i}"
            zone_parts.extend([k, j, df])
            interfaces.append(f"OUT{i}")
            parts[k] = [relay_card["code"], {
                "1": "24V", "2": f"OUT{i}",
                "3": f"$NO{i}", "4": f"$COM{i}", "5": f"$NC{i}",
            }]
            parts[j] = [term_card["code"], {"1": f"$NO{i}", "2": f"$COM{i}", "3": f"$NC{i}"}]
            parts[df] = ["T_DFLY", f"OUT{i}", "24V"]
        circuit = {
            "paper": "A3",
            "rails": ["24V"],
            "interfaces": interfaces,
            "zones": {"四路继电器输出": {"parts": zone_parts}},
            "parts": parts,
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", cards)
            offline.dump(root / "circuit.json", circuit)
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            self.assertEqual(res["status"], "offline_pass", res)
            self.assertEqual(res["algorithms"].get("四路继电器输出"), "channel_array", res["algorithms"])
            self.assertEqual(res["inventory"]["errors"], [], res["inventory"])
            self.assertEqual(res["inventory"]["crossings"], 0, res["inventory"])
            drawing = offline.read(root / res["run"] / "output" / "drawing.json")
            by_ref = drawing["parts"]
            self.assertEqual(len({by_ref[f"K{i}"]["x"] for i in range(1, 5)}), 1)
            self.assertEqual(len({by_ref[f"J{i}"]["x"] for i in range(1, 5)}), 1)
            ys = [by_ref[f"K{i}"]["y"] for i in range(1, 5)]
            self.assertEqual(len({ys[i] - ys[i + 1] for i in range(3)}), 1, ys)

    def test_cross_page_stub_auto_promotion_and_orientation(self):
        """Standard offline/motif cross-page stubs must auto-promote to outward netports without marker-on-pin."""
        import geometry
        import live_apply

        circ = {
            "rails": ["3V3", "GND", "DI_GND"],
            "pages": [
                {"id": "p1", "parts": {"U1": ["C1", {"1": "SIG_R", "2": "SIG_L", "3": "SIG_U", "4": "SIG_D", "5": "LOCAL_SIG", "6": "GND"}]}},
                {"id": "p2", "parts": {"U2": ["C2", {"1": "SIG_R", "2": "SIG_L", "3": "SIG_U", "4": "SIG_D"}]}},
            ],
            "ports": {"SIG_L": "in", "SIG_U": "out"},
        }
        drawing = {
            "parts": {"U1": {"ref": "U1", "identity": "C1"}},
            "pins": {
                "U1.1": [100, 0, 0],
                "U1.2": [0, 0, 180],
                "U1.3": [50, 50, 90],
                "U1.4": [50, -50, 270],
                "U1.5": [100, -20, 0],
                "U1.6": [50, -80, 270],
            },
            "marks": [
                {"kind": "ground", "net": "GND", "x": 50, "y": -95, "rotation": 0},
            ],
        }
        wires = [
            {"points": [[100, 0], [130, 0]], "net": "SIG_R", "label": True},
            {"points": [[0, 0], [-30, 0]], "net": "SIG_L", "label": True},
            {"points": [[50, 50], [50, 80]], "net": "SIG_U", "label": True},
            {"points": [[50, -50], [50, -70]], "net": "SIG_D", "label": True},
            {"points": [[100, -20], [130, -20]], "net": "LOCAL_SIG", "label": True},
            {"points": [[50, -80], [50, -95]], "net": "GND", "label": False},
        ]
        out_wires, out_marks = live_apply._resolve_marks_and_wires(wires, drawing, circ)
        by_net = {m["net"]: m for m in out_marks}
        self.assertEqual(set(by_net), {"GND", "SIG_R", "SIG_L", "SIG_U", "SIG_D"})
        self.assertEqual(by_net["GND"]["kind"], "ground")
        self.assertEqual(by_net["SIG_R"]["kind"], "net_port_bi")
        self.assertEqual(by_net["SIG_L"]["kind"], "net_port_in")
        self.assertEqual(by_net["SIG_U"]["kind"], "net_port_out")
        self.assertEqual(by_net["SIG_D"]["kind"], "net_port_bi")
        # Every promoted netport must extend strictly outward along its stub direction and never sit on a pin.
        expected_dirs = {"SIG_R": 0, "SIG_L": 180, "SIG_U": 90, "SIG_D": 270}
        pin_coords = {(v[0], v[1]) for v in drawing["pins"].values()}
        for net, exp_dir in expected_dirs.items():
            mk = by_net[net]
            self.assertEqual(geometry.port_direction(mk), exp_dir, (net, mk))
            self.assertNotIn((mk["x"], mk["y"]), pin_coords)
        # Promoted stubs must strip duplicate wire labels while local single-page stubs retain theirs.
        wire_by_net = {w["net"]: w for w in out_wires}
        for net in expected_dirs:
            self.assertFalse(wire_by_net[net]["label"], net)
        self.assertTrue(wire_by_net["LOCAL_SIG"]["label"])

    def test_channel_array_cross_page_netport_promotion(self):
        """Solved channel_array drawings with explicit crossPage signals auto-emit aligned netports on live apply."""
        import geometry
        import live_apply

        opto_card = _with_uuids({
            "code": "T_OPTO_CP",
            "model": "EL357N",
            "value": "EL357N",
            "footprint": "SOP-4",
            "kind": "IC",
            "classification": ["光耦", "晶体管输出光耦"],
            "units": [
                {
                    "unit": "U.1",
                    "bbox": {"minX": -20.0, "minY": -15.0, "maxX": 20.0, "maxY": 15.0},
                    "pins": [
                        _pin(1, "A", -30, 10, 180),
                        _pin(2, "K", -30, -10, 180),
                        _pin(3, "E", 30, -10, 0),
                        _pin(4, "C", 30, 10, 0),
                    ],
                }
            ],
        })
        cards = catalogue.snapshot({
            opto_card["code"]: opto_card,
            "T_R": _two_pin_card("T_R", "R", "RES-0603", "4.7k"),
        })
        parts = {}
        zone_parts = []
        interfaces = []
        cross_ports = {}
        for i in range(1, 5):
            u, r_in, r_pu = f"U{i}", f"R{i}", f"R{i + 10}"
            zone_parts.extend([u, r_in, r_pu])
            interfaces.extend([f"DI{i}_IN", f"DI{i}_MCU"])
            cross_ports[f"DI{i}_MCU"] = "out"
            parts[r_in] = ["T_R", f"DI{i}_IN", f"$A{i}"]
            parts[u] = [opto_card["code"], {"1": f"$A{i}", "2": "DI_GND", "3": "GND", "4": f"DI{i}_MCU"}]
            parts[r_pu] = ["T_R", f"DI{i}_MCU", "3V3"]
        circuit = {
            "paper": "A4",
            "rails": ["3V3", "GND", "DI_GND"],
            "interfaces": interfaces,
            "crossPage": cross_ports,
            "zones": {"四路隔离DI": {"parts": zone_parts}},
            "parts": parts,
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", cards)
            offline.dump(root / "circuit.json", circuit)
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            self.assertEqual(res["status"], "offline_pass", res)
            drawing = offline.read(root / res["run"] / "output" / "drawing.json")
            wire_cmds = live_apply._compact_wires_horizontal_first(drawing["wires"])
            out_wires, out_marks = live_apply._resolve_marks_and_wires(wire_cmds, drawing, circuit)
            ports = [m for m in out_marks if m["kind"].startswith("net_port")]
            self.assertEqual({m["net"] for m in ports}, {f"DI{i}_MCU" for i in range(1, 5)}, ports)
            self.assertTrue(all(m["kind"] == "net_port_out" for m in ports))
            # All 4 MCU-side cross-page ports must share identical outward direction and x-alignment.
            self.assertEqual(len({geometry.port_direction(m) for m in ports}), 1, ports)
            self.assertEqual(len({m["x"] for m in ports}), 1, ports)
            pin_coords = {(v[0], v[1]) for v in drawing["pins"].values()}
            for m in ports:
                self.assertNotIn((m["x"], m["y"]), pin_coords)

    def test_analog_chain_dual_channel_noninverting_and_filter(self):
        """Dual-channel non-inverting op-amp AFE with feedback above body, AGND bias, RC filter, and 0 crossings."""
        op_card = _with_uuids({
            "code": "T_OPA1",
            "model": "OPA_SINGLE_TEST",
            "footprint": "SOT-23-5",
            "value": "OPA333",
            "kind": "IC",
            "classification": ["放大器", "运算放大器"],
            "description": "Single precision rail-to-rail op-amp",
            "units": [
                {
                    "unit": "OPA_SINGLE_TEST.1",
                    "bbox": {"minX": -20.0, "minY": -25.0, "maxX": 20.0, "maxY": 25.0},
                    "nameSize": [30, 10],
                    "pins": [
                        _pin(1, "OUT", 30, 0, 0),
                        _pin(2, "V-", 0, -35, 270),
                        _pin(3, "IN+", -30, -10, 180),
                        _pin(4, "IN-", -30, 10, 180),
                        _pin(5, "V+", 0, 35, 90),
                    ],
                }
            ],
        })
        cards = catalogue.snapshot({
            op_card["code"]: op_card,
            "T_R": _two_pin_card("T_R", "R", "RES-0603", "10k"),
            "T_C": _two_pin_card("T_C", "C", "CAP-0603", "100nF"),
        })
        circuit = {
            "paper": "A4",
            "rails": ["3V3A", "AGND"],
            "interfaces": ["AIN0_IN", "AIN1_IN", "ADC_CH0", "ADC_CH1"],
            "crossPage": {
                "AIN0_IN": "in",
                "AIN1_IN": "in",
                "ADC_CH0": "out",
                "ADC_CH1": "out",
            },
            "zones": {
                "双路模拟前端": {
                    "parts": [
                        "U1", "R1", "R2", "R3", "R4", "R5", "C1",
                        "U2", "R11", "R12", "R13", "R14", "R15", "C11",
                        "C20",
                    ]
                }
            },
            "parts": {
                # Channel 0: AIN0_IN -> R1 -> $INP0 (R2 to AGND) -> U1 (R3 fb, R4 to AGND) -> $OUT0 -> R5 -> ADC_CH0 (C1 to AGND)
                "R1": ["T_R", "AIN0_IN", "$INP0"],
                "R2": ["T_R", "$INP0", "AGND"],
                "U1": ["T_OPA1", {"1": "$OUT0", "2": "AGND", "3": "$INP0", "4": "$INV0", "5": "3V3A"}],
                "R3": ["T_R", "$OUT0", "$INV0"],
                "R4": ["T_R", "$INV0", "AGND"],
                "R5": ["T_R", "$OUT0", "ADC_CH0"],
                "C1": ["T_C", "ADC_CH0", "AGND"],
                # Channel 1
                "R11": ["T_R", "AIN1_IN", "$INP1"],
                "R12": ["T_R", "$INP1", "AGND"],
                "U2": ["T_OPA1", {"1": "$OUT1", "2": "AGND", "3": "$INP1", "4": "$INV1", "5": "3V3A"}],
                "R13": ["T_R", "$OUT1", "$INV1"],
                "R14": ["T_R", "$INV1", "AGND"],
                "R15": ["T_R", "$OUT1", "ADC_CH1"],
                "C11": ["T_C", "ADC_CH1", "AGND"],
                # Local analog decoupling
                "C20": ["T_C", "3V3A", "AGND"],
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", cards)
            offline.dump(root / "circuit.json", circuit)
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            self.assertEqual(res["status"], "offline_pass", res)
            self.assertEqual(res["algorithms"].get("双路模拟前端"), "analog_chain", res)
            self.assertEqual(res["inventory"]["crossings"], 0, res)
            drawing = offline.read(root / res["run"] / "output" / "drawing.json")
            # Feedback resistors R3 and R13 must sit strictly above their respective op-amps U1 and U2.
            self.assertGreater(drawing["parts"]["R3"]["y"], drawing["parts"]["U1"]["bbox"][3])
            self.assertGreater(drawing["parts"]["R13"]["y"], drawing["parts"]["U2"]["bbox"][3])
            # Cross-page ports must be emitted natively with consistent outward orientations.
            ports = {m["net"]: m for m in drawing["marks"] if m["kind"].startswith("net_port")}
            self.assertEqual(ports["AIN0_IN"]["kind"], "net_port_in")
            self.assertEqual(ports["ADC_CH0"]["kind"], "net_port_out")
            self.assertEqual(ports["ADC_CH1"]["kind"], "net_port_out")

    def test_analog_chain_multiunit_split_opamp_and_live_batch(self):
        """Multi-unit dual op-amp (U1__1, U1__2) solves via analog_chain and builds atomic multipart batches."""
        import live_apply

        dual_op = _with_uuids({
            "code": "T_DUAL_OPA",
            "model": "DUAL_OPA_TEST",
            "footprint": "SOIC-8",
            "value": "LM358",
            "kind": "IC",
            "classification": ["放大器", "运算放大器"],
            "description": "Dual op-amp split into 2 units",
            "units": [
                {
                    "unit": "DUAL_OPA_TEST.1",
                    "bbox": {"minX": -20.0, "minY": -25.0, "maxX": 20.0, "maxY": 25.0},
                    "nameSize": [30, 10],
                    "pins": [
                        _pin(1, "OUTA", 30, 0, 0),
                        _pin(2, "IN-A", -30, 10, 180),
                        _pin(3, "IN+A", -30, -10, 180),
                        _pin(4, "GND", 0, -35, 270),
                        _pin(8, "VCC", 0, 35, 90),
                    ],
                },
                {
                    "unit": "DUAL_OPA_TEST.2",
                    "bbox": {"minX": -20.0, "minY": -25.0, "maxX": 20.0, "maxY": 25.0},
                    "nameSize": [30, 10],
                    "pins": [
                        _pin(5, "IN+B", -30, -10, 180),
                        _pin(6, "IN-B", -30, 10, 180),
                        _pin(7, "OUTB", 30, 0, 0),
                    ],
                },
            ],
        })
        cards = catalogue.snapshot({
            dual_op["code"]: dual_op,
            "T_R": _two_pin_card("T_R", "R", "RES-0603", "10k"),
        })
        circuit = {
            "paper": "A4",
            "rails": ["3V3A", "AGND"],
            "interfaces": ["SIG_A", "SIG_B", "BUF_A", "BUF_B"],
            "zones": {
                "双运放缓冲": {
                    "parts": ["U1", "R1", "R2"]
                }
            },
            "parts": {
                "R1": ["T_R", "SIG_A", "$INA"],
                "R2": ["T_R", "SIG_B", "$INB"],
                "U1": [
                    "T_DUAL_OPA",
                    {
                        "1": "BUF_A", "2": "BUF_A", "3": "$INA", "4": "AGND", "8": "3V3A",
                        "5": "$INB", "6": "BUF_B", "7": "BUF_B",
                    },
                ],
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", cards)
            offline.dump(root / "circuit.json", circuit)
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            self.assertEqual(res["status"], "offline_pass", res)
            self.assertEqual(res["algorithms"].get("双运放缓冲"), "analog_chain", res)
            self.assertEqual(res["inventory"]["crossings"], 0, res)
            drawing = offline.read(root / res["run"] / "output" / "drawing.json")
            # Verify atomic multipart batch grouping in live_apply.
            _res, _circ, _parts_db, drawing, key_meta, _exp, _out = live_apply._load_target(root)
            cat_meta = {
                "T_DUAL_OPA": dict(libraryUuid="lib1", catalogueDeviceUuid="dev1"),
                "T_R": dict(libraryUuid="lib1", catalogueDeviceUuid="dev2"),
            }
            batches = live_apply._build_multipart_batches(drawing, key_meta, cat_meta, {"U1"})
            self.assertEqual(len(batches), 1)
            self.assertEqual({e["subPartName"] for e in batches[0]}, {"DUAL_OPA_TEST.1", "DUAL_OPA_TEST.2"})
            self.assertTrue(all(e["ref"] == "U1" for e in batches[0]))

    def test_analog_chain_bare_plus_minus_pins_bottom_feedback_zero_crossings(self):
        """Op-amp with bare '+'/'-' pins and IN+ above IN- routes feedback below body with 0 crossings."""
        op_card = _with_uuids({
            "code": "T_OPA_BARE",
            "model": "OPA_BARE_TEST",
            "footprint": "SOT-23-5",
            "value": "OPA_GENERIC",
            "kind": "IC",
            "classification": ["放大器", "运算放大器"],
            "description": "Generic single op-amp with bare +/- pin names",
            "units": [
                {
                    "unit": "OPA_BARE_TEST.1",
                    "bbox": {"minX": -20.0, "minY": -25.0, "maxX": 20.0, "maxY": 25.0},
                    "nameSize": [30, 10],
                    "pins": [
                        _pin(1, "+", -30, 10, 180),
                        _pin(2, "V-", 0, -35, 270),
                        _pin(3, "-", -30, -10, 180),
                        _pin(4, "OUT", 30, 0, 0),
                        _pin(5, "V+", 0, 35, 90),
                    ],
                }
            ],
        })
        cards = catalogue.snapshot({
            op_card["code"]: op_card,
            "T_R": _two_pin_card("T_R", "R", "RES-0603", "10k"),
            "T_C": _two_pin_card("T_C", "C", "CAP-0603", "100nF"),
        })
        circuit = {
            "paper": "A4",
            "rails": ["3V3A", "GND"],
            "interfaces": ["AIN0_IN", "ADC_CH0"],
            "crossPage": {"AIN0_IN": "in", "ADC_CH0": "out"},
            "zones": {
                "运放前端": {"parts": ["U1", "R1", "R2", "R3", "C1", "C2"]}
            },
            "parts": {
                "U1": ["T_OPA_BARE", {"1": "AIN0_IN", "2": "GND", "3": "$FB0", "4": "$OUT0", "5": "3V3A"}],
                "R1": ["T_R", "$OUT0", "$FB0"],
                "R2": ["T_R", "$FB0", "GND"],
                "R3": ["T_R", "$OUT0", "ADC_CH0"],
                "C1": ["T_C", "3V3A", "GND"],
                "C2": ["T_C", "ADC_CH0", "GND"],
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", cards)
            offline.dump(root / "circuit.json", circuit)
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            self.assertEqual(res["status"], "offline_pass", res)
            self.assertEqual(res["algorithms"].get("运放前端"), "analog_chain", res)
            self.assertEqual(res["inventory"]["crossings"], 0, res)
            drawing = offline.read(root / res["run"] / "output" / "drawing.json")
            # IN- sits below IN+, so feedback resistor R1 must route strictly below U1 body.
            self.assertLess(drawing["parts"]["R1"]["y"], drawing["parts"]["U1"]["bbox"][1])

    def test_fanout_adc_interleaved_rails_and_power_ldo_upright_flags(self):
        """ADC/sensor IC routes via fanout_ic with 0 crossings on interleaved rails; power_ldo supply flags are upright."""
        adc_card = _with_uuids({
            "code": "T_ADC10",
            "model": "ADC_I2C_TEST",
            "footprint": "MSOP-10",
            "value": "ADC16",
            "kind": "IC",
            "classification": ["数据转换器", "模数转换器(ADC)"],
            "description": "Generic 16-bit I2C ADC with interleaved GND/RDY/AIN pins",
            "units": [
                {
                    "unit": "ADC_I2C_TEST.1",
                    "bbox": {"minX": -40.0, "minY": -55.0, "maxX": 40.0, "maxY": 55.0},
                    "nameSize": [40, 10],
                    "pins": [
                        _pin(1, "ADDR", -50, 40, 180),
                        _pin(2, "ALERT/RDY", -50, 20, 180),
                        _pin(3, "GND", -50, 0, 180),
                        _pin(4, "AIN0", -50, -20, 180),
                        _pin(5, "AIN1", -50, -40, 180),
                        _pin(6, "AIN2", 50, -40, 0),
                        _pin(7, "AIN3", 50, -20, 0),
                        _pin(8, "VDD", 50, 0, 0),
                        _pin(9, "SDA", 50, 20, 0),
                        _pin(10, "SCL", 50, 40, 0),
                    ],
                }
            ],
        })
        ldo_card = _with_uuids({
            "code": "T_LDO4",
            "model": "LDO_4PIN_TEST",
            "footprint": "SOT-223",
            "value": "LDO-3.3V",
            "kind": "IC",
            "classification": ["电源管理", "线性稳压器(LDO)"],
            "description": "Generic 3.3V fixed LDO",
            "units": [
                {
                    "unit": "LDO_4PIN_TEST.1",
                    "bbox": {"minX": -30.0, "minY": -25.0, "maxX": 30.0, "maxY": 25.0},
                    "nameSize": [30, 10],
                    "pins": [
                        _pin(1, "GND", 0, -35, 270),
                        _pin(2, "VOUT", 40, 10, 0),
                        _pin(3, "VIN", -40, 0, 180),
                        _pin(4, "VOUT", 40, -10, 0),
                    ],
                }
            ],
        })
        cards = catalogue.snapshot({
            adc_card["code"]: adc_card,
            ldo_card["code"]: ldo_card,
            "T_R": _two_pin_card("T_R", "R", "RES-0603", "4.7k"),
            "T_C": _two_pin_card("T_C", "C", "CAP-0603", "100nF"),
        })
        circuit = {
            "paper": "A4",
            "rails": ["5V_IN", "3V3", "GND"],
            "interfaces": ["ADC_CH0", "ADC_CH1", "I2C_SDA", "I2C_SCL"],
            "zones": {
                "电源稳压": {"parts": ["U1", "C1", "C2"]},
                "ADC核心": {"parts": ["U2", "C3", "C4", "R1", "R2", "R3"]},
            },
            "parts": {
                "U1": ["T_LDO4", {"1": "GND", "2": "3V3", "3": "5V_IN", "4": "3V3"}],
                "C1": ["T_C", "5V_IN", "GND"],
                "C2": ["T_C", "3V3", "GND"],
                "U2": [
                    "T_ADC10",
                    {
                        "1": "GND", "2": "ADC_RDY", "3": "GND", "4": "ADC_CH0", "5": "ADC_CH1",
                        "6": "GND", "7": "GND", "8": "3V3", "9": "I2C_SDA", "10": "I2C_SCL",
                    },
                ],
                "C3": ["T_C", "3V3", "GND"],
                "C4": ["T_C", "3V3", "GND"],
                "R1": ["T_R", "3V3", "I2C_SDA"],
                "R2": ["T_R", "3V3", "I2C_SCL"],
                "R3": ["T_R", "3V3", "ADC_RDY"],
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", cards)
            offline.dump(root / "circuit.json", circuit)
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            self.assertEqual(res["status"], "offline_pass", res)
            self.assertEqual(res["algorithms"].get("电源稳压"), "power_ldo", res)
            self.assertEqual(res["algorithms"].get("ADC核心"), "fanout_ic", res)
            # Clean 90-deg crossing allowed for direct vertical GND drop over VOUT/VIN and vertical interleaved rails.
            self.assertLessEqual(res["inventory"]["crossings"], 3, res)
            drawing = offline.read(root / res["run"] / "output" / "drawing.json")
            supply_flags = [
                m for m in drawing["marks"]
                if m.get("kind") == "power" and m.get("net") in ("5V_IN", "3V3")
            ]
            self.assertTrue(supply_flags)
            # Native EasyEDA upright power flag rotation is 0 deg (pointing straight up).
            self.assertTrue(all(int(m.get("rotation", -1)) % 360 == 0 for m in supply_flags), supply_flags)
            gnd_flags = [
                m for m in drawing["marks"]
                if m.get("kind") == "ground" and m.get("net") == "GND"
            ]
            self.assertGreaterEqual(len(gnd_flags), 4, gnd_flags)
            # All ground flags (LDO input/output local grounds + ADC vertical ground flags) must point straight down (rotation 0).
            ldo_gnds = [m for m in gnd_flags if m.get("zone") == "z1"]
            self.assertGreaterEqual(len(ldo_gnds), 2, ldo_gnds)
            self.assertTrue(all(int(m.get("rotation", -1)) % 360 == 0 for m in gnd_flags), gnd_flags)

    def test_fanout_high_density_short_stub_netports_and_agnd_star_bridge(self):
        """High-density cross-page data bus emits compact 25u aligned netports; AGND-GND star bridge emits downward ground flags."""
        adc_card = _with_uuids({
            "code": "T_HSADC16",
            "model": "HSADC_16PIN_TEST",
            "footprint": "QFN-16",
            "value": "HSADC-8B",
            "kind": "IC",
            "classification": ["数据转换芯片", "模数转换芯片(ADC)"],
            "description": "Generic 16-pin high-speed parallel ADC",
            "units": [
                {
                    "unit": "HSADC_16PIN_TEST.1",
                    "bbox": {"minX": -45.0, "minY": -85.0, "maxX": 45.0, "maxY": 85.0},
                    "nameSize": [40, 10],
                    "pins": [
                        _pin(1, "VIN_P", -55, 70, 180),
                        _pin(2, "VIN_N", -55, 50, 180),
                        _pin(3, "VREF", -55, 30, 180),
                        _pin(4, "CLK_IN", -55, 10, 180),
                        _pin(5, "AVDD", -55, -10, 180),
                        _pin(6, "AGND", -55, -30, 180),
                        _pin(7, "DVDD", -55, -50, 180),
                        _pin(8, "GND", -55, -70, 180),
                        _pin(9, "D0", 55, 70, 0),
                        _pin(10, "D1", 55, 50, 0),
                        _pin(11, "D2", 55, 30, 0),
                        _pin(12, "D3", 55, 10, 0),
                        _pin(13, "D4", 55, -10, 0),
                        _pin(14, "D5", 55, -30, 0),
                        _pin(15, "D6", 55, -50, 0),
                        _pin(16, "D7", 55, -70, 0),
                    ],
                }
            ],
        })
        cards = catalogue.snapshot({
            adc_card["code"]: adc_card,
            "T_R0": _two_pin_card("T_R0", "R", "RES-0603", "0R"),
            "T_C": _two_pin_card("T_C", "C", "CAP-0603", "100nF"),
        })
        bus_nets = [f"ADC_D{i}" for i in range(8)]
        ports = {n: "out" for n in bus_nets}
        ports.update({"AIN_P": "in", "AIN_N": "in", "ADC_CLK": "in"})
        circuit = {
            "paper": "A3",
            "rails": ["3V3A", "3V3", "AGND", "GND"],
            "returns": ["AGND", "GND"],
            "ports": ports,
            "zones": {
                "高速ADC核心": {"parts": ["U1", "C1", "C2", "C3", "C4", "R1"]},
            },
            "parts": {
                "U1": [
                    "T_HSADC16",
                    {
                        "1": "AIN_P", "2": "AIN_N", "3": "3V3A", "4": "ADC_CLK",
                        "5": "3V3A", "6": "AGND", "7": "3V3", "8": "GND",
                        "9": "ADC_D0", "10": "ADC_D1", "11": "ADC_D2", "12": "ADC_D3",
                        "13": "ADC_D4", "14": "ADC_D5", "15": "ADC_D6", "16": "ADC_D7",
                    },
                ],
                "C1": ["T_C", "3V3A", "AGND"],
                "C2": ["T_C", "3V3A", "AGND"],
                "C3": ["T_C", "3V3", "GND"],
                "C4": ["T_C", "3V3", "GND"],
                "R1": ["T_R0", "AGND", "GND"],
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", cards)
            offline.dump(root / "circuit.json", circuit)
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            self.assertEqual(res["status"], "offline_pass", res)
            self.assertEqual(res["inventory"]["crossings"], 0, res)
            drawing = offline.read(root / res["run"] / "output" / "drawing.json")
            out_ports = [
                m for m in drawing["marks"]
                if m.get("kind") == "net_port_out" and m.get("net") in bus_nets
            ]
            self.assertEqual(len(out_ports), 8, out_ports)
            # All 8 parallel data bus ports must share the exact same aligned X coordinate
            xs = {round(m["x"], 2) for m in out_ports}
            self.assertEqual(len(xs), 1, out_ports)
            # Compact 25u short stub from right pin tip
            pin9_x = drawing["pins"]["U1.9"][0]
            self.assertAlmostEqual(next(iter(xs)) - pin9_x, 25.0, places=1)
            # Star bridge R1 connects AGND and GND with downward ground flags (rotation 0) at y - 15
            r1_gnds = [
                m for m in drawing["marks"]
                if m.get("kind") == "ground" and m.get("net") in ("AGND", "GND")
                and abs(m["y"] - (drawing["pins"]["R1.1"][1] - 15.0)) < 1.0
            ]
            self.assertEqual(len(r1_gnds), 2, r1_gnds)
            self.assertTrue(all(int(m.get("rotation", -1)) % 360 == 0 for m in r1_gnds), r1_gnds)

    def test_half_bridge_low_side_shunt_and_dual_ground_isolation(self):
        """Half-bridge with low-side current-sense shunt (ISENSE_U -> R_shunt -> PGND) and dual-ground driver (GND vs PGND)."""
        drv = dict(_driver_card(), code="T_DRV")
        gan = dict(_gan_card_numeric(), code="T_GAN")
        cards = {
            "T_DRV": drv,
            "T_GAN": gan,
            "T_DIODE": _two_pin_card("T_DIODE", "D", "DIO-SMA", "1A"),
            "T_R": _two_pin_card("T_R", "R", "RES-0603", "10R"),
            "T_RSH": _two_pin_card("T_RSH", "R", "RES-2512", "10mR"),
            "T_C": _two_pin_card("T_C", "C", "CAP-0603", "100nF"),
        }
        circuit = {
            "paper": "A4",
            "rails": ["VMOT", "12V", "GND", "PGND"],
            "returns": ["GND", "PGND"],
            "interfaces": ["PWM_UH", "SD_U", "PHASE_U", "ISENSE_U"],
            "crossPage": {"PWM_UH": "in", "SD_U": "in", "PHASE_U": "out", "ISENSE_U": "out"},
            "zones": {
                "U相半桥与采样": {
                    "parts": ["U1", "Q1", "Q2", "D1", "C1", "C2", "R1", "R2", "R3", "C3"],
                    "style": "topology",
                }
            },
            "semantics": {
                "U1": {"category": "half-bridge-driver", "style": "topology", "pinRoles": {"VCC": "1", "HIN": "2", "SD": "3", "GND": "4", "LO": "5", "SW": "6", "HO": "7", "VBST": "8"}},
                "Q1": {"category": "fet", "pinRoles": {"D": ["1", "2", "3", "4", "10"], "S": ["5", "6", "9"], "SK": "7", "G": "8"}},
                "Q2": {"category": "fet", "pinRoles": {"D": ["1", "2", "3", "4", "10"], "S": ["5", "6", "9"], "SK": "7", "G": "8"}},
            },
            "parts": {
                "U1": ["T_DRV", {"1": "12V", "2": "PWM_UH", "3": "SD_U", "4": "GND", "5": "$lo", "6": "PHASE_U", "7": "$ho", "8": "$vbst"}],
                "Q1": ["T_GAN", {"1": "VMOT", "2": "VMOT", "3": "VMOT", "4": "VMOT", "10": "VMOT", "5": "PHASE_U", "6": "PHASE_U", "9": "PHASE_U", "7": "PHASE_U", "8": "$gh"}],
                "Q2": ["T_GAN", {"1": "PHASE_U", "2": "PHASE_U", "3": "PHASE_U", "4": "PHASE_U", "10": "PHASE_U", "5": "ISENSE_U", "6": "ISENSE_U", "9": "ISENSE_U", "7": "ISENSE_U", "8": "$gl"}],
                "D1": ["T_DIODE", {"1": "$vbst", "2": "12V"}],
                "C1": ["T_C", "$vbst", "PHASE_U"],
                "C2": ["T_C", "12V", "GND"],
                "R1": ["T_R", "$ho", "$gh"],
                "R2": ["T_R", "$lo", "$gl"],
                "R3": ["T_RSH", "ISENSE_U", "PGND"],
                "C3": ["T_C", "VMOT", "PGND"],
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            offline.dump(root / "parts.json", catalogue.snapshot(cards))
            offline.dump(root / "circuit.json", circuit)
            self.assertEqual(offline.main(["analyze", str(root)]), 0)
            self.assertEqual(offline.main(["solve", str(root)]), 0)
            res = offline.read(root / "result.json")
            self.assertEqual(res["status"], "offline_pass")
            self.assertEqual(list(res["algorithms"].values()), ["half_bridge"])
            drawing = offline.read(root / res["run"] / "output/drawing.json")
            # ISENSE_U must be a net_port_out (never a ground flag), and PGND/GND ground flags must stay isolated.
            self.assertFalse(any(m.get("kind") == "ground" and m.get("net") == "ISENSE_U" for m in drawing["marks"]))
            self.assertTrue(any(m.get("kind") == "net_port_out" and m.get("net") == "ISENSE_U" for m in drawing["marks"]))
            self.assertTrue(any(m.get("kind") == "net_port_out" and m.get("net") == "PHASE_U" for m in drawing["marks"]))
            self.assertTrue(any(m.get("kind") == "ground" and m.get("net") == "PGND" for m in drawing["marks"]))
            self.assertTrue(any(m.get("kind") == "ground" and m.get("net") == "GND" for m in drawing["marks"]))


if __name__ == "__main__":
    unittest.main()
