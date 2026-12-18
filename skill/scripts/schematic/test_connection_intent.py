"""Minimal, de-identified facts from one human-drawn MCU page.

CAP_A vs CAP_B rail separation, a physical junction and two interior X
crossings, a two-terminal sheet-local short, and a scoped temperature port.
Coordinates and names below are synthetic; no original project is embedded.
"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from connection_intent import compile_intent, local_failures, trace_drawing
from live import read
from test_portable import invoke


class ScopedReference(TestCase):
    def test_independent_drawn_islands_and_scoped_logical_signals(self):
        drawing = [
            ('ctrl', (0, 10), (60, 10)),    # Reference supply, two interior Xs
            ('ctrl', (20, 0), (20, 20)),   # Another signal (not a junction)
            ('ctrl', (40, 0), (40, 20)),   # Another signal (not a junction)
            ('ctrl', (50, 10), (50, 22)),  # Real tee
            ('ctrl', (0, 40), (60, 40)),   # Main supply, separate
            ('ctrl', (0, 60), (10, 60)),   # MCU signal source
            ('ctrl', (20, 60), (30, 60)),  # Peripheral signal destination
            ('ctrl', (0, 80), (10, 80)),   # Temperature input
            ('ctrl', (20, 80), (30, 80)),  # Other ADC input
            ('main', (0, 80), (10, 80)),   # Temperature chain
            ('sense', (20, 80), (30, 80)), # Other ADC chain
            ('spare', (0, 80), (10, 80)), # Identical coordinates, different page
        ]
        t = [
            ('MCU.VREF', 'ctrl', (0, 10), 'net'), ('C_A.1', 'ctrl', (60, 10), 'net'),
            ('C_B.1', 'ctrl', (50, 22), 'net'), ('C_MAIN.1', 'ctrl', (0, 40), 'net'),
            ('X1.1', 'ctrl', (20, 0), 'net'), ('X2.1', 'ctrl', (40, 0), 'net'),
            ('MCU.IO', 'ctrl', (0, 60), 'net'), ('FLASH.CLK', 'ctrl', (30, 60), 'net'),
            ('MCU.TEMP', 'ctrl', (0, 80), 'net'), ('R_T.1', 'main', (0, 80), 'net'),
            ('MCU.ADC', 'ctrl', (20, 80), 'net'), ('R_A.1', 'sense', (20, 80), 'net'),
            ('R_S.1', 'spare', (0, 80), 'net'),
            ('MCU.NC', 'ctrl', (65, 65), '!NC'), ('MCU.OPEN', 'ctrl', (70, 70), '!OPEN'),
        ]
        ports = [
            ('link-T', 'ctrl', (10, 80), 'in'), ('link-T', 'main', (10, 80), 'out'),
            ('link-A', 'ctrl', (30, 80), 'in'), ('link-A', 'sense', (30, 80), 'out'),
        ]
        r = trace_drawing(drawing, t, [('ctrl', (10, 60), (20, 60))], ports,
                          labels=[('ctrl', (0, 60), 'LOCAL_IO'), ('ctrl', (30, 60), 'FLASH_CLK'),
                                  ('main', (0, 80), 'ADC'), ('sense', (20, 80), 'ADC'),
                                  ('spare', (0, 80), 'ADC')])
        self.assertEqual(len({island for text, island in r['visible'] if text == 'ADC'}), 3)
        self.assertEqual(len(r['states']), 15)
        self.assertEqual(r['states']['MCU.NC'], '!NC')
        self.assertEqual(r['states']['MCU.OPEN'], '!OPEN')
        self.assertEqual(r['crossings'], [('ctrl', 0, 1), ('ctrl', 0, 2)])
        self.assertEqual(r['nets'], sorted([
            ['C_A.1', 'C_B.1', 'MCU.VREF'], ['C_MAIN.1'], ['X1.1'], ['X2.1'],
            ['FLASH.CLK', 'MCU.IO'], ['MCU.TEMP', 'R_T.1'], ['MCU.ADC', 'R_A.1'], ['R_S.1'],
        ]))
        self.assertNotEqual(r['physical']['MCU.IO'], r['physical']['FLASH.CLK'])
        self.assertNotEqual(r['physical']['MCU.TEMP'], r['physical']['R_T.1'])
        with self.assertRaisesRegex(ValueError, 'explicit peer'):
            trace_drawing(drawing, t, ports=ports[:1])
        with self.assertRaisesRegex(ValueError, 'unexpected wire'):
            trace_drawing(drawing, t + [('J.X', 'ctrl', (20, 10), '!NC')])

    def test_overlay_cannot_reassign_pins_or_merge_names(self):
        pins = {'U1.1': 'REF', 'C1.1': 'REF', 'C2.1': 'VMAIN', 'U1.2': '!NC',
                'U1.3': 'IO', 'U2.1': 'IO', 'U1.4': 'TEMP', 'U1.5': 'AUX'}
        own = dict(zip(pins, pins))
        doc = dict(sheet='control', local=[['U1.1','C1.1']],
                   aliases=[dict(pins=['U1.3','U2.1'], labels=['IO','FLASH_CLK'])],
                   ports=[dict(id='temperature', pin='U1.4', direction='in',
                               peers=[dict(sheet='main', port='therm', direction='out')])])
        result = compile_intent(doc, pins, own)
        self.assertEqual(result['aliases'][0]['net'], 'IO')
        self.assertEqual(result['ports'][0]['net'], 'TEMP')
        self.assertEqual(len(local_failures({'intent':{'connectionIntent':result}},
                                            {'U1.1':{1}, 'C1.1':{2}})), 1)
        self.assertFalse(local_failures({'intent':{'connectionIntent':result}},
                                        {'U1.1':{1}, 'C1.1':{1}}))
        for other in ('C2.1', 'U1.2'):
            with self.assertRaises(ValueError):
                compile_intent(dict(doc, local=[['U1.1',other]]), pins, own)
        with self.assertRaisesRegex(ValueError, 'shadows'):
            compile_intent(dict(doc, aliases=[dict(pins=['U1.3','U2.1'], labels=['IO','AUX'])]), pins, own)

    def test_offline_analyze_solve_check_integrated(self):
        with TemporaryDirectory() as td:
            wood = Path(td) / 'case'
            invoke('new', wood, '--example', 'filter')
            source = wood / 'circuit.json'
            d = read(source)
            d['connectionIntent'] = {
                'sheet': 'analog',
                'local': [['R11.2','C11.1']],
                'ports': [{'id':'ADC_LINK', 'pin':'R10.1', 'direction':'in',
                           'peers':[{'sheet':'sensor','port':'AFE_OUT','direction':'out'}]}],
            }
            source.write_text(json.dumps(d, ensure_ascii=False), encoding='utf8')
            invoke('analyze', wood)
            contract = read(wood / 'analysis.json')['connectionIntent']
            self.assertEqual(contract['local'][0]['net'], '$negA')
            self.assertEqual(contract['ports'][0]['net'], 'AIN')
            solved = invoke('solve', wood)
            p = read(wood / solved['run'] / 'output/drawing.json')
            self.assertTrue(any(m['net']=='AIN' and m['kind']=='net_port_in' for m in p['marks']))
            invoke('check', wood)
            d['connectionIntent']['ports'][0]['peers'] = []
            source.write_text(json.dumps(d, ensure_ascii=False), encoding='utf8')
            invoke('analyze', wood, code=2)
