"""Executable regression checks using frozen local evidence. No editor connection."""

from copy import deepcopy
from pathlib import Path
from unittest import TestCase

from anatomy import decompose, witness
from automatic import inputs, local_candidates, verification_inputs
from geometry import flag_area
from layout import topology
from live import read
from visual import evaluate

project = Path(__file__).resolve().parents[3] / "project"
root = project / "auto-e"
ref = project / "_reference"


class Graph(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.origin = []
        cls.pages = {}
        for k in ["left", "right"]:
            f = root / k
            cls.origin.extend(read(f / "evidence/pin-origin.json"))
            cls.pages[k] = read(verification_inputs(f / read(f / "output/verify.json")["source"])[0])[
                "result"
            ]

    def test_equivalent(self):
        a = witness(self.origin, self.pages)
        self.assertEqual(
            (
                a["originalPhysical"],
                a["targetPhysical"],
                a["pins"],
                a["networks"],
                a["anonymous"],
                a["errors"],
            ),
            (101, 102, 232, 73, 66, []),
        )
        self.assertEqual({x["pin"] for x in self.origin if x["source"] == "R59"}, set("123456"))

    def test_nonbijection(self):
        with self.assertRaises(ValueError):
            witness(self.origin + [self.origin[0]], self.pages)

    def test_shorted_channels(self):
        d = deepcopy(self.pages)
        for c in d["right"]["components"]:
            for q in c.get("pins", []):
                if q.get("net") == "R_OUT":
                    q["net"] = "L_OUT"
        self.assertIn("partitions", [x[0] for x in witness(self.origin, d)["errors"]])

    def test_nc_is_not_open(self):
        src = deepcopy(self.origin)
        src[3]["nc"] = True
        self.assertTrue(witness(src, self.pages)["errors"])

    def test_anonymous_partitions(self):
        d = deepcopy(self.pages)
        seen = []
        for c in d["left"]["components"]:
            if c["componentType"] == "part":
                for p in c["pins"]:
                    if p["net"].startswith("$") and p["net"] not in [q["net"] for q in seen]:
                        seen.append(p)
        seen[0]["net"], seen[1]["net"] = seen[1]["net"], seen[0]["net"]
        self.assertTrue(witness(self.origin, d)["errors"])

    def test_no_unresolved(self):
        d = deepcopy(self.pages)
        next(c for c in d["left"]["components"] if c["componentType"] == "part")["pins"][0][
            "netUnresolved"
        ] = True
        self.assertTrue(witness(self.origin, d)["errors"])

    def test_ports(self):
        m = dict(kind="net_port_in", net="input", x=5, y=20, rotation=270)
        self.assertGreater(flag_area(m)[3], 50)
        self.assertLess(flag_area(dict(m, rotation=90))[1], 0)

    def test_electrical_analysis(self):
        s = read(root / "left/design.json")
        a = decompose(s)
        self.assertEqual(len(a["transistors"]), 12)
        self.assertEqual(len(a["channels"]), 1)
        self.assertIn({"C16", "R40"}, [set(t["members"]) for t in a["parallel"]])
        self.assertIn({"Q14", "Q15"}, [set(t["members"]) for t in a["commonEmitters"]])
        s["connectivity"]["components"].append(s["connectivity"]["components"][0])
        with self.assertRaises(ValueError):
            decompose(s)

    def test_order_and_net_rename(self):
        s, z, m, sz, sh = inputs(root / "left")
        ir = s["connectivity"]
        ir["connections"].reverse()
        ir["components"].reverse()
        policy = z["channel"]
        for t in policy["stages"]:
            t["members"].reverse()
        changes = {
            n["name"]: "X" + str(i) for i, n in enumerate(ir["nets"]) if not n["name"].startswith("$")
        }
        for t in ir["nets"]:
            t["name"] = changes.get(t["name"], t["name"])
        for k in ["rails", "signals"]:
            s["intent"][k] = [changes[n] for n in s["intent"][k]]
        for t in policy["stages"]:
            if "supply" in t:
                t["supply"] = changes[t["supply"]]
        log = []
        self.assertTrue(local_candidates(s, m, sz, sh, "channel", policy, log), log)

    def test_changed_branch_count(self):
        s, z, m, sz, sh = inputs(root / "left")
        drop = {"Q24", "R50", "R49", "Q23", "R47", "R48"}
        ir = s["connectivity"]
        ir["connections"] = [l for l in ir["connections"] if l["componentId"] not in drop]
        ir["components"] = [c for c in ir["components"] if c["id"] not in drop]
        for k in drop:
            s["intent"]["roles"]["channel"].pop(k)
        q = z["channel"]
        for t in q["stages"]:
            t["members"] = [r for r in t["members"] if r not in drop]
        q["paths"] = [row for row in q["paths"] if not set(row) & drop]
        log = []
        self.assertTrue(local_candidates(s, m, sz, sh, "channel", q, log), log)

    def test_broken_outer_loop(self):
        f = root / "left"
        s = read(f / "design.json")
        p = read(f / "output/drawing.json")
        intent = read(f / "intent.json")
        loop = intent["zones"]["channel"]["loops"][0]
        n = topology(s)[loop["output"]]
        w = max(
            [w for w in p["wires"] if w["net"] == n],
            key=lambda w: abs(w["points"][0][0] - w["points"][1][0]),
        )
        p["wires"].remove(w)
        self.assertIn("split-feedback", [t[0] for t in evaluate(s, intent, p)["errors"]])

    def test_native_mirrors(self):
        for name, d in self.pages.items():
            p = read(root / name / "output/drawing.json")
            mirrored = [c for c in d["components"] if c["componentType"] == "part" and c.get("mirror")]
            self.assertGreater(len(mirrored), 3)
            for c in mirrored:
                for q in c["pins"]:
                    self.assertEqual(
                        [q["x"], q["y"], q["rotation"]], p["pins"][c["designator"] + "." + q["pinNumber"]]
                    )

    def test_reference_coverage(self):
        a = read(ref / "cases.json")
        cases = [t for t in a if t["page"].split("/")[0] in ["ab", "desktop", "rk", "g474", "supply"]]
        self.assertGreaterEqual(len(cases), 66)
        self.assertEqual(len({t["page"] for t in cases}), 16)
        for t in cases:
            self.assertTrue(t["pins"] and t["segments"] and t["focus"], t["title"])
            self.assertTrue((ref / t["native"]["file"]).exists())

    def test_under_ten_terminal_gap(self):
        from types import SimpleNamespace

        from close_net import complete
        from layout import Drawing

        def run(wrong):
            d = SimpleNamespace(
                wires=[],
                marks=[],
                parts={"test": {"bbox": (0, -1, 10, 1)}},
                reserved=[],
                common="return",
                variation=0,
                pins={"a.1": [0, 0, 0], "b.1": [5, 0, 180]},
                nets={"a.1": "sense", "b.1": "other" if wrong else "sense"},
                zone="a",
            )
            d.pos = lambda v: v
            d.path = Drawing.path.__get__(d)
            return complete(d)

        self.assertEqual(run(False).wires[0]["points"], [(0, 0), (5, 0)])
        with self.assertRaisesRegex(ValueError, "obstructed pin"):
            run(True)

    def test_coupled_matrix(self):
        f = project / "auto-f/pa"
        s, z, m, sz, sh = inputs(f)
        policy = z["bridge"]
        s["connectivity"]["components"].reverse()
        policy["stages"][0]["coupled"].reverse()
        lg = []
        variants = local_candidates(s, m, sz, sh, "bridge", policy, lg)
        self.assertTrue(variants, lg)
        p = variants[0]["plan"]
        self.assertEqual(len(p["parts"]), 48)
        self.assertEqual(len(p["pins"]), 142)
        self.assertEqual(len([v for v in p["marks"] if v["net"] == "PVDD"]), 1)
        self.assertEqual(len([x for x in p["pins"] if x not in topology(s)]), 4)

    def test_reject_misbound_filter(self):
        f = project / "auto-f/pa"
        s, z, m, sz, sh = inputs(f)
        q = z["bridge"]
        q["stages"][0]["coupled"][0] = "CN1"
        self.assertFalse(local_candidates(s, m, sz, sh, "bridge", q, []))

    def test_cross_page_packages(self):
        for key, n, phys in [
            ("rk", 29, 497),
            ("g474", 4, 208),
            ("supply", 2, 168),
            ("desktop", 4, 200),
            ("ab", 2, 143),
        ]:
            r = read(ref / key / "identity.json")
            self.assertEqual(len(r["documents"]), n)
            self.assertEqual((r["counts"]["physical"], r["errors"]), (phys, []))
