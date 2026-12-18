import unittest
from copy import deepcopy

from audit import edges, islands
from layout import on
from rail_glyph_reroute import repair
from visual import mark_readability


def wire(net, a, b, label=False):
    return dict(zone="Z", net=net, label=label, points=[a,b])


def plan(kind, net, xy, wires, pins=None):
    return dict(parts={}, pins=pins or {}, marks=[dict(zone="Z", kind=kind, net=net,
                            rotation=0,x=xy[0],y=xy[1])], wires=wires)


class RailGlyphReattachment(unittest.TestCase):
    def test_reversed_stem_can_shorten_to_existing_branch_point(self):
        p=plan('power','SUP',(20,15),[wire('SUP',(20,15),(20,0)),wire('SUP',(0,0),(20,0)),
                                      wire('RET',(0,20),(40,20))],{"U1.1":(0,0,0)})
        old=deepcopy(p)
        self.assertTrue(mark_readability(p,glyph_zones={'Z'})['errors'])
        q,changed=repair(p,{'Z'})
        self.assertEqual(p,old)
        self.assertEqual(len(changed),1)
        self.assertEqual(q['wires'][-1],p['wires'][-1])
        self.assertFalse(mark_readability(q,glyph_zones={'Z'})['errors'])
        self.assertEqual(q['marks'][0]['rotation'],0)
        rr,_=islands(edges(q))
        z=q['marks'][0]
        lines=edges(q)
        at=lambda x,y: {r for r,(a,b,_,_) in zip(rr,lines) if on((x,y),a,b)}
        self.assertEqual(at(0,0),at(z['x'],z['y']))
        self.assertEqual(len(at(0,0)),1)

    def test_dependent_shared_stem_is_not_removed(self):
        p=plan('power','SUP',(20,15),[wire('SUP',(20,15),(20,0)),wire('SUP',(0,0),(20,0)),
                                      wire('SUP',(20,5),(32,5)),wire('RET',(0,20),(40,20))])
        self.assertEqual(repair(p,{'Z'}),(p,[]))
        self.assertTrue(mark_readability(p,glyph_zones={'Z'})['errors'])

    def test_bbox_clearance_is_not_painted_hit_or_a_short(self):
        p=plan('ground','RET',(0,0),[wire('OTHER',(9,-18),(10,-18))])
        q=mark_readability(p,glyph_zones={'Z'})
        self.assertEqual(len(q['glyphEnvelopeOnWire']),1)
        self.assertEqual(q['glyphOnWire'],[])
        self.assertEqual(q['errors'],[])
        self.assertEqual(repair(p,{'Z'}),(p,[]))

    def test_non_opt_in_is_noop(self):
        p=plan('ground','RET',(0,0),[wire('OTHER',(-20,-13),(20,-13))])
        self.assertEqual(repair(p,set()),(p,[]))
        self.assertTrue(mark_readability(p)['glyphOnWire'])
        self.assertEqual(mark_readability(p)['errors'],[])
