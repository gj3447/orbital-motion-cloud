import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import secret_problems as sp  # noqa: E402

PYTHON = Path(os.environ.get('OMC_GRAPH_PYTHON', ROOT.parent / 'THE_GREAT_FLOW/.cache/graph-engineering/.venv/bin/python'))
NS = sp.NS


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for name in (sp.GRAPH, sp.BASE, sp.SHAPES):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / name, self.root / name)
        self.model = json.loads((ROOT / sp.GRAPH).read_text())

    def write(self, change):
        model = copy.deepcopy(self.model)
        change({node['id']: node for node in model['@graph']}, model)
        (self.root / sp.GRAPH).write_text(json.dumps(model))


class StructureTests(Base):
    def test_open_problems_name_the_next_actor_and_clearing_condition(self):
        report = sp.remaining()
        self.assertEqual(len(report['open']) + len(report['resolved']),
                         sum(1 for node in self.model['@graph'] if node['type'] == 'Blocker'))
        for row in report['open']:
            self.assertTrue(row['next']['owner'] and row['next']['state'] != 'VERIFIED' and row['clearWhen'])
        decision = [row for row in report['open'] if row['needsUserDecision']]
        self.assertEqual([row['next']['state'] for row in decision], ['WAITING_USER'])

    def test_reference_to_an_unknown_node_is_rejected(self):
        self.write(lambda nodes, _: nodes[NS + 'path:mhc-chain'].update(goalStep=NS + 'step:missing'))
        with self.assertRaisesRegex(ValueError, 'unknown'):
            sp.load(self.root)

    def test_owner_is_referenced_from_the_plan_not_redeclared(self):
        self.write(lambda _, model: model['@graph'].append(
            {'id': 'urn:omc:memory-plan:owner:omc', 'type': 'Owner', 'label': 'omc', 'authority': 'SECONDARY_AI'}))
        with self.assertRaisesRegex(ValueError, 'namespace'):
            sp.load(self.root)

    def test_redefined_vocabulary_term_is_rejected(self):
        self.write(lambda _, model: model['@context'].update(proof={'@id': 'dp:evidence', '@type': '@id'}))
        with self.assertRaisesRegex(ValueError, 'vocabulary'):
            sp.load(self.root)

    def test_changed_user_source_bytes_fail(self):
        _, _, nodes = sp.load(self.root)
        target = self.root / 'records/2026-12-03/secret-delivery/user-verbatim.txt'
        target.parent.mkdir(parents=True)
        for node in nodes.values():
            if node['type'] == 'SourceArtifact' and 'path' in node:
                (self.root / node['path']).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(ROOT / node['path'], self.root / node['path'])
        self.assertEqual(sp.verify_sources(nodes, self.root)['PINNED_BYTES'], 1)
        target.write_bytes(target.read_bytes() + b'x')
        with self.assertRaisesRegex(ValueError, 'Pinned source changed'):
            sp.verify_sources(nodes, self.root)


@unittest.skipUnless(PYTHON.is_file(), 'NOT_HYDRATED: pinned graph Python environment is missing')
class ShaclTests(Base):
    """Known violating inputs must be selected by the shared SHACL shapes and the exact-answer queries."""

    def check(self):
        code = ('import sys, json; sys.path.insert(0, sys.argv[1]); from pathlib import Path; from scripts import secret_problems as sp\n'
                'try:\n sp.check(Path(sys.argv[2])); print("PASS")\nexcept ValueError as e:\n print(str(e)[:4000])')
        return subprocess.run([str(PYTHON), '-c', code, str(ROOT), str(self.root)], capture_output=True, text=True).stdout

    def copy_sources(self):
        for node in self.model['@graph']:
            if node['type'] == 'SourceArtifact' and 'path' in node:
                (self.root / node['path']).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(ROOT / node['path'], self.root / node['path'])

    def test_current_graph_passes_and_violations_are_caught(self):
        self.copy_sources()
        self.assertEqual(self.check().strip(), 'PASS')
        cases = {
            'A user-decision blocker needs a user-decision step':
                lambda n, _: n[NS + 'step:credential-decision'].update(stepKind='TECHNICAL', stepState='WAITING_OWNER', decisionFor=[]),
            'Every current blocker needs one resolution path':
                lambda n, m: m['@graph'].remove(n[NS + 'path:checkout-behind']),
            'proof': lambda n, _: n[NS + 'step:launch-dev01'].pop('proof'),
            'Verified user decision requires USER_PRIMARY proof':
                lambda n, _: n[NS + 'step:credential-decision'].update(stepState='VERIFIED', proof=NS + 'source:doc'),
            'matching diagnosis scopes':
                lambda n, _: n[NS + 'diagnosis:mhc-chain'].update(timeScope='HISTORICAL_ONLY'),
            'Wrong competency answer':
                lambda n, _: n[NS + 'step:mhc-commit'].update(assignedTo='urn:omc:memory-plan:owner:omc'),
        }
        for message, change in cases.items():
            with self.subTest(message):
                self.write(change)
                self.assertIn(message, self.check())


if __name__ == '__main__':
    unittest.main()
