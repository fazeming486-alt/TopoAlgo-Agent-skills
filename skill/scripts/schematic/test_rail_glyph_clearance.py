import unittest
from copy import deepcopy

from rail_glyph_clearance import clearance
from visual import mark_readability


class RailGlyphClearance(unittest.TestCase):
    def before(self):
        return dict(parts={}, pins={"load.1": (-40,0,0)}, marks=[
                {"zone":"z","kind":"ground","net":"GND","rotation":0,"x":0,"y":-10}
            ], wires=[
                {"zone":"z","net":"GND","label":False,"points":[(-40,0),(0,0)]},
                {"zone":"z","net":"GND","label":False,"points":[(0,0),(0,-10)]},
                {"zone":"z","net":"VBUS","label":False,"points":[(-8,-23),(8,-23)]}
            ])
    def test_detour_keeps_upstream_contact_and_clears_unrelated_wire(self):
        p=self.before(); frozen=deepcopy(p)
        self.assertEqual(len(mark_readability(p)["glyphOnWire"]),1)
        after,repairs=clearance(p)
        self.assertEqual(p,frozen)
        self.assertEqual(len(repairs),1)
        self.assertEqual(mark_readability(after)["glyphOnWire"],[])
        self.assertEqual(after["wires"][1]["points"][0],(0,0))
        self.assertEqual(after["wires"][1]["net"],"GND")
        self.assertEqual(after["wires"][2],frozen["wires"][2])

    def test_never_relocate_a_stem_with_a_dependent_pin(self):
        p=self.before(); p["pins"]["tap.1"]=(0,-5,0)
        after,repairs=clearance(p)
        self.assertEqual(repairs,[])
        self.assertEqual(after,p)
