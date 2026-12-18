"""Offline checks for the native power/return visibility model."""

import unittest

from geometry import MARK_TEXT_CLEARANCE, flag_glyph, rectangle
from visual import mark_readability


def wire(net, a, b):
    return {"wireId": net, "net": net, "points": [a, b], "zone": "afe", "label": False}


def ground(x, y, rotation=0):
    return dict(zone="afe", kind="ground", net="GND", x=x, y=y, rotation=rotation)


class TestMarkReadability(unittest.TestCase):
    def test_native_ground_bar_reaches_both_feedback_wires(self):
        # Minimal coordinates from the R9 T08 native export, not a solver fixture.
        # Its two horizontal ground symbols touch their unrelated 301u feedback returns.
        # The archived offline preview showed only the ground name, not these strokes.
        marks = [ground(286, 306, 270), ground(692, 306, 270)]
        plan = dict(
            marks=marks,
            wires=[
                wire("$OUT0", (131, 301), (351, 301)),
                wire("$OUT1", (537, 301), (757, 301)),
                wire("GND", (306, 306), (286, 306)),
                wire("GND", (712, 306), (692, 306)),
            ],
        )
        self.assertIn(((276, 316), (276, 296)), flag_glyph(marks[0]))
        report = mark_readability(plan, {"afe"})
        self.assertEqual([hit[3] for hit in report["glyphOnWire"]], ["$OUT0", "$OUT1"])
        self.assertEqual(report["errors"], report["glyphOnWire"])
        self.assertFalse(report["nativeMeasured"])
        # Outside the calibrated layout scope, surface findings without promoting them to hard errors.
        self.assertFalse(mark_readability(plan)["errors"])
        plan["wires"][0]["points"] = [(131, 293), (351, 293)]
        plan["wires"][1]["points"] = [(537, 293), (757, 293)]
        self.assertFalse(mark_readability(plan, {"afe"})["errors"])

    def test_current_r9_caption_gap_is_a_real_readability_failure(self):
        # The adjacent attributes do not intersect, but their clear gap is below one 5u tick.
        plan = dict(
            marks=[ground(550, 610)],
            wires=[],
            parts={"U801": {"zone": "afe"}},
            predicted=[dict(id="U801.Name", bbox=rectangle((560, 580, 608, 588)))],
        )
        before = mark_readability(plan, {"afe"})
        self.assertEqual(before["minCaptionAttributeGap"], 2.2)
        self.assertEqual(before["errors"][0][:4], ["flag-caption-clearance", "afe", "GND", "U801.Name"])
        plan["predicted"][0]["bbox"] = rectangle((560, 568, 608, 568 + 8))
        after = mark_readability(plan, {"afe"})
        self.assertEqual(after["minCaptionAttributeGap"], MARK_TEXT_CLEARANCE)
        self.assertFalse(after["errors"])


if __name__ == "__main__":
    unittest.main()
