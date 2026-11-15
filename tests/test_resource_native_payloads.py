"""Real DGX corpus/model contract checks before the native broker cutover."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
OWNER = ROOT.parent / 'METAHUMOTONIC_DASHBOARD'
sys.path.insert(0, str(OWNER / 'scripts'))
import resource_native
import resource_remote
from resource_remote_corpus_worker import audit


@unittest.skipUnless(os.environ.get('OMC_RESOURCE_PAYLOADS') == '1', 'Explicit native DGX payload checks')
class PayloadTests(unittest.TestCase):
    def test_corpus_and_model_contracts_under_dedicated_account(self):
        registration = json.loads((ROOT / '.cache/native-resource/dgx/candidate.json').read_text())
        entry = registration['endpoints']['host:dgx']
        service = json.loads((OWNER / 'graph/resource-policy.json').read_text())['remote_omc_proposal']['service']
        text = '한글과 Unicode 😀 keep exact bytes.'
        corpus = resource_native.encoded(dict(uid='migration:corpus', source_uri='urn:fixture:migration', text=text,
            sha256=hashlib.sha256(text.encode()).hexdigest())).decode() + '\n'
        proposal = resource_native.encoded(dict(schema='omc-placement-proposal-input/1',
            uuid='GPU-ffed5bca-3452-8e9e-03fb-b2a4d8f40bc5', service_uid=service['service_uid'],
            context_digest='sha256:' + hashlib.sha256(b'native-migration-contract').hexdigest(),
            hardware_summary={'scope': 'native compatibility test'},
            candidates=[{'id': 'candidate:verify-native', 'summary': {'eligible': True}}])).decode()
        with (OWNER / '.cache/resource-broker/execution.lock').open('a') as lock, tempfile.TemporaryDirectory() as tmp:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = subprocess.run([sys.executable, str(OWNER / 'scripts/resource_broker.py'), 'status'], check=True, capture_output=True, timeout=15)
            self.assertFalse(any(j.get('reservation_active') for j in json.loads(result.stdout)['jobs']))
            config = resource_native.registration_path(tmp); config.parent.mkdir(parents=True)
            config.write_bytes(resource_native.encoded(registration)); config.chmod(0o600)
            def call(action, payload): return resource_native.call(tmp, 'host:dgx', 'dgx', action, payload)
            for template, inline in [(resource_remote.CORPUS_TEMPLATE, corpus), (resource_remote.PROPOSAL_TEMPLATE, proposal)]:
                selected = os.environ.get('OMC_RESOURCE_PAYLOAD_TEMPLATE')
                self.assertIn(selected, (None, resource_remote.CORPUS_TEMPLATE, resource_remote.PROPOSAL_TEMPLATE))
                if selected and template != selected: continue
                run_id = 'native-payload-' + secrets.token_hex(8)
                spec = dict(template=template, code_sha256=entry['binary_sha256'], limits=resource_remote.LIMITS,
                    input=dict(path='/dw/native-compatibility-input', input_inline=inline,
                               size_bytes=len(inline.encode()), sha256=hashlib.sha256(inline.encode()).hexdigest()))
                if template == resource_remote.PROPOSAL_TEMPLATE: spec['service'] = service
                started = call('start', dict(run_id=run_id, spec=spec))
                self.assertEqual(started['status'], 'GATED', started)
                time.sleep(30)
                final = call('status', dict(run_id=run_id))
                path = ROOT / '.cache/native-resource/dgx' / (run_id + '.json')
                path.write_text(json.dumps(final, indent=2) + '\n')
                print(json.dumps({'template': template, 'run_id': run_id, 'status': final['status'],
                                  'termination_confirmed': final.get('termination_confirmed')}), flush=True)
                self.assertEqual(final['status'], 'SUCCEEDED', final)
                self.assertTrue(final['termination_confirmed'])
                self.assertTrue(resource_remote.validate_result(spec, final))
                if template == resource_remote.CORPUS_TEMPLATE:
                    self.assertEqual(final['receipt']['workload']['result'], audit(corpus.encode()))
                else:
                    self.assertEqual(final['receipt']['workload']['candidate_id'], 'candidate:verify-native')
                    self.assertTrue(final['receipt']['workload']['verified'])


if __name__ == '__main__': unittest.main()
