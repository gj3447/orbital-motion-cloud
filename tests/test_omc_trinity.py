import copy
import itertools
import json
import subprocess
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
        self.assertEqual(set(trinity.development_work(model,'d04')['areas']),
                         {'omc:trinity:recovery_flow', 'omc:trinity:market'})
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

    def test_domains_bind_their_own_live_decision_function(self):
        model = trinity.load()
        trinity.verify_decision_bindings(model)
        area = next(a for a in trinity.areas(model) if a['controllerGroup'] == 'tools')
        area['decisionPart'] = next(p['id'] for p in area['parts'] if p['symbol'] == 'validatePlan')
        with self.assertRaisesRegex(ValueError, 'Decision implementation has no domain call'):
            trinity.verify_decision_bindings(model)

    def test_owner_refusal_survives_planning_without_granting_admission(self):
        from scripts import cluster_owner, program_launch
        error = subprocess.CompletedProcess([], 2, b'{"status":"REJECTED","reason":"Interpreter changed"}', b'')
        node = {'ssh': ['local'], 'python': '/usr/bin/python3', 'runner': '/runner', 'config': '/config'}
        with patch.object(cluster_owner, 'command', return_value=['local']), patch.object(
                subprocess, 'run', return_value=error), self.assertRaises(program_launch.AdmissionBlocked) as exc:
            cluster_owner.query(node)
        self.assertEqual(exc.exception.diagnostic['code'], 'INTERPRETER_CHANGED')
        self.assertIs(exc.exception.diagnostic['observation_verified'], False)
        for body in (b'{', b'{"status":"READY","reason":"Interpreter changed"}',
                     b'{"status":"REJECTED","reason":"private log"}', b'x' * 4097):
            error.stdout = body
            self.assertEqual(str(cluster_owner.query_failure(error)), 'Cluster query failed: exit 2')

    def test_unbound_pressure_is_not_attributed_to_a_waiting_worker(self):
        from scripts import launch_pool, program_launch
        registry = {'programs': {'ci': {'max_disk_bytes': 400}}, 'nodes': {'worker': {}}}
        plan = {'status': 'WAITING', 'selected': None, 'memory_bytes': 100,
                'candidates': [{'node': 'worker', 'eligible': False, 'reason': 'OWNER_BUSY'}]}
        pools = {'pools': {'pve': {'nodes': [], 'observers': ['observer'], 'status': 'PRESSURE'}}}
        with patch.object(program_launch, 'load', return_value=registry), patch.object(
                program_launch, 'validate', return_value=registry), patch.object(
                program_launch, 'plan', return_value=plan), patch.object(launch_pool, 'status', return_value=pools):
            result = trinity.diagnose_program('ci', None)
        self.assertFalse(result['reservation_created'])
        self.assertIsNone(result['candidates'][0]['registered_writer_pool'])
        self.assertEqual(result['candidates'][0]['reason'], 'OWNER_BUSY')
        self.assertEqual(result['pool_status'], pools)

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
