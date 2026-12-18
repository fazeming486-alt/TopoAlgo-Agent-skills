"""Cross-stage topology mutations, live receipt replay and independent negative checks."""

from copy import deepcopy
from hashlib import sha256
from tempfile import TemporaryDirectory
from unittest import TestCase

from audit import review
from automatic import inputs, verification_inputs
from board import reconcile
from live import dump, read
from test_automatic import ROOT, fixture, freeze, generate
from visual import evaluate


def cascade_sample(count, index, span, offset=20, direction="forward"):
    from automatic import local_candidates
    from geometry import shape
    from test_schematic import branch_sample, measured

    spec, _, _ = branch_sample(count + span, offset=offset)
    roles = list(spec["intent"]["roles"]["test"])
    row = roles[:count]
    via = roles[count:]
    spec["intent"]["signals"] = ["Input", "Output"]
    ir = spec["connectivity"]
    ir["nets"] = []
    ir["connections"] = []

    def link(role, a, b):
        for j, n in enumerate([a, b], 1):
            if not any(r["id"] == n for r in ir["nets"]):
                ir["nets"].append({"id": n, "name": n})
            ir["connections"].append({"componentId": role, "pinNumber": str(j), "netId": n})

    seq = ["Input"] + ["$N" + str(i) for i in range(1, count)] + ["Output"]
    for i, r in enumerate(row):
        link(r, seq[i], seq[i + 1])
    arc = [seq[-1]] + ["$FB" + str(i) for i in range(1, span)] + [seq[index]]
    for i, r in enumerate(via):
        link(r, arc[i], arc[i + 1])
    source = next(p for p in measured["components"] if p.get("designator") == "R1")
    parts = []
    shapes = {}
    sizes = {}
    for j, r in enumerate(roles):
        item = deepcopy(source)
        item["designator"] = r
        for p in item["pins"]:
            delta = (1 if p["pinNumber"] == "2" else -1) * (-1 if j % 2 else 1)
            p.update(x=item["x"] + delta * offset, y=item["y"], rotation=0 if delta > 0 else 180)
        parts.append(item)
        shapes[r] = [shape(item, a) for a in range(0, 360, 90)]
        sizes[r] = {"Designator": (12, 8), "Name": (16, 8)}
    policy = {
        "title": "Multi-stage",
        "direction": direction,
        "core": row,
        "paths": [row],
        "stages": [{"kind": "signal", "members": [r]} for r in row],
        "loops": [{"output": row[-1] + ".2", "sense": row[index] + ".1", "via": via}],
    }
    history = []
    result = local_candidates(spec, {"components": parts}, sizes, shapes, "test", policy, history)
    if not result:
        raise AssertionError([v["errors"][:2] for v in history])
    return spec, {"zones": {"test": policy}}, result[0]["plan"]


class CrossStage(TestCase):
    def test_feedback_depth_direction_and_return(self):
        for n, i, k, s in [(3, 0, 1, 20), (5, 1, 2, 25), (7, 2, 3, 30), (4, 1, 3, 20)]:
            with self.subTest(length=n, via=k, sense=i):
                spec, intent, p = cascade_sample(n, i, k, s)
                report = evaluate(spec, intent, p)
                self.assertFalse(report["errors"])
                self.assertEqual(len(report["paths"]), n - 1)
                self.assertEqual(len(p["parts"]), n + k)
                arc = intent["zones"]["test"]["loops"][0]
                self.assertGreater(abs(p["parts"][arc["via"][0]]["y"]), abs(p["parts"]["R1"]["y"]))
                if k > 1:
                    arc["via"].reverse()
                    self.assertIn("feedback-order", [q[0] for q in evaluate(spec, intent, p)["errors"]])

    def test_reverse_and_mirrored_routes(self):
        from visual import matched_channel

        spec, it, p = cascade_sample(5, 1, 2, direction="reverse")
        self.assertLess(p["parts"]["R5"]["x"], p["parts"]["R1"]["x"])
        self.assertFalse(evaluate(spec, it, p)["errors"])
        roles = {"a": {"u": "u", "r": "r"}, "b": {"x1": "x1", "x2": "x2"}}
        group = {"zones": ["a", "b"], "mode": "mirror", "pairs": [["u", "x1"], ["r", "x2"]]}
        plan = {
            "parts": {
                k: {"x": x, "y": 10, "rotation": ang}
                for k, x, ang in [("u", 10, 0), ("r", 40, 180), ("x1", 110, 180), ("x2", 80, 0)]
            },
            "wires": [
                {"zone": z, "net": z, "points": [(x, 10), (x + dx, 10)]}
                for z, x, dx in [("a", 10, 30), ("b", 110, -30)]
            ],
        }
        self.assertFalse(matched_channel(plan, group, roles))
        plan["wires"][0]["points"][1] = (35, 10)
        self.assertEqual(matched_channel(plan, group, roles)[0][0], "channel-wiring")

    def test_cut_and_crosstalk(self):
        spec, intent, p = cascade_sample(5, 1, 2)
        bad = deepcopy(p)
        bad["wires"] = [w for w in bad["wires"] if w["net"] != "$FB1"]
        self.assertIn("split-feedback", [q[0] for q in evaluate(spec, intent, bad)["errors"]])
        bad = deepcopy(p)
        bad["wires"] = [w for w in bad["wires"] if w["net"] != "$N3"]
        self.assertIn("split-path", [q[0] for q in evaluate(spec, intent, bad)["errors"]])

    def test_asymmetric_domains(self):
        with TemporaryDirectory() as tmp:
            r = fixture(tmp, "d")
            intent = read(r / "intent.json")
            intent["zones"]["conversion"]["railDomains"][-1]["returnNet"] = "VSS"
            dump(r / "intent.json", intent)
            self.assertRaises(ValueError, inputs, r)

    def test_symbol_paths(self):
        from board import pages_for
        from identity import index_symbols

        self.assertEqual(len(pages_for(ROOT / "auto-c")), 2)
        ir = {"components": []}
        bindings = {}
        for path in ["/a", "/b"]:
            for u in ["A", "B"]:
                k = path + u
                ir["components"].append(
                    {"id": k, "ref": "U", "pins": [{"number": "1" if u == "A" else "2"}]}
                )
                bindings[k] = {"path": path, "physical": "U", "unit": u}
        self.assertEqual(len(index_symbols(ir, bindings)), 4)
        bindings["/aB"]["unit"] = "A"
        self.assertRaises(ValueError, index_symbols, ir, bindings)
        bindings["/aB"]["unit"] = "B"
        ir["components"][0]["pins"][0]["number"] = "2"
        self.assertRaises(ValueError, index_symbols, ir, bindings)

    def test_two_board_plans(self):
        from layout import intersects
        from partition import adaptive_partition

        for n, w, h, block in [
            (3, 850, 450, [450, 0, 850, 120]),
            (6, 1170, 825, [450, 0, 1170, 220]),
            (11, 1655, 1170, [960, 0, 1655, 190]),
        ]:
            choices = {str(i): {"w": 150 + 10 * (i % 3), "h": 120 + 20 * (i % 2)} for i in range(n)}
            spec = {"intent": {"sheet": [0, 0, w, h], "keepouts": [block]}}
            candidates = adaptive_partition(spec, choices)
            self.assertTrue(candidates)
            for _, frames in candidates:
                self.assertEqual(len(frames), n)
                for key, rect in frames.items():
                    self.assertFalse(intersects(rect, block))
                    self.assertFalse(
                        any(intersects(rect, other) for k, other in frames.items() if k != key)
                    )


class Migration(TestCase):
    def test_names_and_order(self):
        with TemporaryDirectory() as tmp:
            r = fixture(tmp, "d")
            spec = read(r / "design.json")
            nets = spec["connectivity"]["nets"]
            names = {n["name"]: ("Z" + n["name"][1:]) for n in nets if not n["name"].startswith("$")}
            for n in nets:
                n["name"] = names.get(n["name"], n["name"])
            for key in ["rails", "signals"]:
                spec["intent"][key] = [names[n] for n in spec["intent"][key]]
            intent = read(r / "intent.json")
            intent["interfaces"] = [names[n] for n in intent["interfaces"]]
            for group in (intent, intent["zones"]["conversion"]):
                for domain in group["railDomains"]:
                    for k, v in domain.items():
                        domain[k] = names[v]
            dump(r / "intent.json", intent)
            ir = spec["connectivity"]
            for c in ir["components"]:
                c["ref"] = "Z" + c["ref"]
            for key in ["components", "connections", "nets"]:
                ir[key].reverse()
            for file in ["metrics", "measured"]:
                f = r / "evidence" / (file + ".json")
                q = read(f)
                for t in q["items"] if file == "metrics" else q["result"]["components"]:
                    if t.get("componentType") == "part":
                        t["designator"] = "Z" + t["designator"]
                dump(f, q)
            freeze(r, spec)
            p = generate(r)
            self.assertFalse(review(spec, p)["errors"])
            self.assertEqual(len(p["pins"]), 117)

    def test_reopen_and_cleanroom(self):
        for code, n, expected in [
            ("c/right", 152, [107, 302, 70, 28]),
            ("c/left", 150, [107, 302, 70, 28]),
            ("d", 117, [43, 117, 29, 22]),
        ]:
            with self.subTest(code=code), TemporaryDirectory() as tmp:
                r = ROOT / ("auto-" + code)
                out = r / "output"
                v = read(out / "verify.json")
                drawing = read(out / "drawing.json")
                if code == "d":
                    candidate = generate(fixture(tmp, code))
                    for name in ("pins", "parts", "marks", "attrs", "frames", "wires"):
                        self.assertEqual(candidate[name], drawing[name], name)
                listing, metrics = verification_inputs(r / v["source"])
                raw = read(listing)["result"]
                spec = read(r / "design.json")
                self.assertFalse(review(spec, drawing, raw, read(metrics)["result"])["errors"])
                self.assertFalse(evaluate(spec, read(r / "intent.json"), drawing, raw)["errors"])
                self.assertEqual(sha256((r / "design.json").read_bytes()).hexdigest(), v["targetSha256"])
                self.assertFalse(v["errors"])
                self.assertEqual(v["netlistPins"], n)
                self.assertEqual([v["board"][k] for k in ("parts", "pins", "nets", "anonymous")], expected)
                self.assertTrue(all(v[k]["passed"] for k in ("check", "bridge-check", "drc")))
                for name, h in v["images"].items():
                    self.assertEqual(sha256((out / name).read_bytes()).hexdigest(), h)

    def test_first_run(self):
        f = ROOT / "auto-d/evidence"
        report = read(f / "first-run.json")
        self.assertNotEqual(report["exit"], 0)
        self.assertEqual(
            sha256((ROOT / "auto-c/evidence/engine-c.zip").read_bytes()).hexdigest(), report["engine"]
        )
        self.assertTrue(
            all("no text slot" in str(v["errors"]) for v in read(f / "first-candidates.json")["local"])
        )
        self.assertIn("parameter", [v[0] for v in read(f / "first-native/verify.json")["errors"]])

    def test_report_strict_drc_without_waiver(self):
        for slug in ("c/right", "c/left", "d"):
            root = ROOT / ("auto-" + slug)
            report = read(root / "output/strict-drc.json")
            self.assertEqual(report["page"], read(root / "design.json")["connectivity"]["documentId"])
            self.assertTrue(report["result"]["strict"])
            if slug == "d":
                self.assertFalse(report["passed"])
                self.assertNotEqual(report["returnCode"], 0)
                self.assertEqual({tuple(q["ports"]) for q in report["locations"]}, {("VDR",), ("VLG",)})
                self.assertTrue(all(q["rule"] == "SHOWDANDLING" for q in report["locations"]))
            else:
                self.assertTrue(report["passed"])

    def test_port_margin(self):
        r = ROOT / "auto-d"
        spec = read(r / "design.json")
        intent = read(r / "intent.json")
        p = read(r / "evidence/port-spacing/drawing.json")
        self.assertEqual([i[0] for i in evaluate(spec, intent, p)["warnings"]].count("port-margin"), 2)
        p = read(r / "output/drawing.json")
        self.assertNotIn("port-margin", [i[0] for i in evaluate(spec, intent, p)["warnings"]])

    def test_invalid_owner(self):
        r = ROOT / "auto-c/right"
        spec = read(r / "design.json")
        intent = read(r / "intent.json")
        p = read(r / "output/drawing.json")
        intent["zones"]["source"]["owners"]["C76"] = "U17.4"
        self.assertIn("owner-mismatch", [i[0] for i in evaluate(spec, intent, p)["errors"]])

    def test_anonymous_short_or_swapped_catalogue(self):
        root = ROOT / "auto-d"
        v = read(root / "output/verify.json")
        listing, _ = verification_inputs(root / v["source"])
        page = read(listing)["result"]
        raw = read(root / "output/netlist.enet")
        spec = read(root / "design.json")

        def check():
            return reconcile({"conversion": spec}, raw, {"conversion": page})["errors"]

        self.assertFalse(check())
        parts = list(raw["components"].values())
        parts[0]["props"]["Supplier Part"] = "different"
        self.assertIn("identity", [k[0] for k in check()])
        pins = [p for c in parts for p in c["pinInfoMap"].values() if p["net"].startswith("$")]
        pins[0]["net"] = next(p["net"] for p in pins if p["net"] != pins[0]["net"])
        self.assertIn("wrong partition", [k[0] for k in check()])
