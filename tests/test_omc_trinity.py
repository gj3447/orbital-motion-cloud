import copy
import itertools
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import omc_trinity as trinity, resource_judgment as judgment


class TrinityResponsibilitiesTests(unittest.TestCase):
    def test_markers_match_real_symbols_and_all_public_entrypoints(self):
        model = trinity.load()
        trinity.verify_symbols(model)
        self.assertEqual(trinity.public_commands(), {cmd.split()[0] for a in trinity.areas(model) for cmd in a['commands']})
        son, = trinity.categories(model, '성자')['roles']
        self.assertEqual(son['role'], 'bhgman:trinity:son')
        self.assertTrue(all(row['parts'] for row in son['areas']))
        self.assertEqual(trinity.development_work(model,'d04')['areas'], ['omc:trinity:market'])
        part = trinity.areas(model)[0]['parts'][0]
        part['symbol'] = 'missing_function'
        with self.assertRaisesRegex(ValueError,'Missing implementation'):
            trinity.verify_symbols(model)

    def test_every_native_program_input_preserves_the_original_resource_policy(self):
        for meta, growth, slot in itertools.product((False,True), repeat=3):
            facts = dict(metadata_room=meta,growth_room=growth,claim_slot=slot)
            expected = ('POOL_METADATA_PRESSURE' if not meta else 'POOL_DISK_HEADROOM' if not growth
                        else 'POOL_ACCOUNTING_FULL' if not slot else 'READY')
            self.assertEqual(judgment.verdict('disk',facts), expected)
        for short, other in itertools.product((False,True), repeat=2):
            self.assertEqual(judgment.verdict('memory', dict(memory_shortfall=short,other_blocker=other)),
                             'ADMISSION_MEMORY_HEALTHY' if not short else
                             'OTHER_RESOURCE_PRESSURE' if other else 'CHECK_REGISTERED_CACHE')
        for capacity, enabled in itertools.product((False,True), repeat=2):
            self.assertEqual(judgment.verdict('routing', dict(capacity=capacity,enabled=enabled)),
                             'HOLD_SATURATED' if not capacity else 'READY' if enabled else 'OBSERVE_ONLY')

    def test_invalid_rules_and_unknown_facts_fail_closed(self):
        original = json.loads(judgment.PROGRAM.read_bytes())
        for expression in ('missing_fact', 'metadata_room OR claim_slot', 'NOT growth_room', 'metadata_room'):
            program = copy.deepcopy(original)
            program['rules'][0]['expression'] = expression
            with self.subTest(expression=expression), self.assertRaises(ValueError):
                judgment.compile_decisions(program)
        with self.assertRaises(ValueError):
            judgment.verdict('disk', {'metadata_room':True})
        with self.assertRaises(ValueError):
            judgment.verdict('routing', {'capacity':1,'enabled':True})

    def test_drifted_program_refused_at_load(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'programs').mkdir()
            (root/'graph').mkdir()
            (root/'graph/omc-trinity.jsonld').write_bytes(trinity.MODEL.read_bytes())
            program = root/'programs/resource-verdicts.json'
            program.write_bytes(judgment.PROGRAM.read_bytes()+b' ')
            judgment.compiled_program.cache_clear()
            self.addCleanup(judgment.compiled_program.cache_clear)
            with patch.object(judgment,'PROGRAM',program), self.assertRaisesRegex(ValueError,'revision'):
                judgment.verdict('routing', {'capacity':True,'enabled':True})
