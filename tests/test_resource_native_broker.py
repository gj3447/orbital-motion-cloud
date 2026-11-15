"""Opt-in production broker canaries for the completed transport cutover."""
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
OWNER = ROOT.parent / 'METAHUMOTONIC_DASHBOARD'
sys.path.insert(0, str(OWNER / 'scripts'))
import resource_broker
import resource_graph
import resource_remote


@unittest.skipUnless(os.environ.get('OMC_NATIVE_BROKER') == '1', 'Explicit real broker native canaries')
class NativeBrokerTests(unittest.TestCase):
    def test_all_registered_remote_templates_keep_broker_lifecycle_and_evidence(self):
        broker = resource_broker.Broker(root=OWNER)
        self.assertFalse(any(j.get('reservation_active') for j in broker.jobs()), 'Existing reservation must be reconciled first')
        inputs = broker.state_dir / 'native-canary-inputs'; inputs.mkdir(mode=0o700, exist_ok=True)
        text = '네이티브 broker 호환성 😀'
        corpus = dict(uid='native:broker:corpus', source_uri='urn:fixture:native-broker', text=text,
                      sha256=hashlib.sha256(text.encode()).hexdigest())
        cases = [(resource_remote.DELL_TEMPLATE, {'uuid': broker.policy['remote_dell_gpu']['uuid'], 'buffer_bytes': 1048576}),
                 (resource_remote.TEMPLATE, {'uuid': broker.policy['remote_gpu']['uuid'], 'buffer_bytes': 1048576}),
                 (resource_remote.CORPUS_TEMPLATE, corpus),
                 (resource_remote.PROPOSAL_TEMPLATE, dict(schema='omc-placement-proposal-input/1',
                    uuid=broker.policy['remote_omc_proposal']['uuid'], service_uid=broker.policy['remote_omc_proposal']['service']['service_uid'],
                    context_digest='sha256:' + hashlib.sha256(b'broker-transport-migration').hexdigest(),
                    hardware_summary={'scope': 'broker native compatibility'}, candidates=[{'id': 'native:verified', 'summary': {'eligible': True}}]))]
        selected = os.environ.get('OMC_NATIVE_BROKER_TEMPLATE')
        self.assertIn(selected, [None] + [t for t,_ in cases])
        for template, value in cases:
            if selected and template != selected: continue
            code = resource_remote.local_code_digest(OWNER, template)
            key = 'native-cutover-' + template.replace('/', '-') + '-' + code[:16]
            path = inputs / (key + '.json')
            raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode() + b'\n'
            if path.exists(): self.assertEqual(path.read_bytes(), raw)
            else: path.write_bytes(raw)
            job = broker.submit(path, key, template)
            if job['state'] == 'QUEUED':
                job = broker.dispatch(job['job_id'], job['revision'])
            print(json.dumps({'template': template, 'job_id': job['job_id'], 'state': job['state']}), flush=True)
            if job.get('reservation_active') and job['state'] != 'VERIFIED':
                time.sleep(30)
                job = broker.reconcile(job['job_id'])
            if job['state'] == 'VERIFIED': job = broker.commit(job['job_id'], job['revision'])
            evidence = ROOT / '.cache/native-resource' / ('broker-' + job['job_id'] + '.json')
            evidence.write_text(json.dumps(job, indent=2, ensure_ascii=False) + '\n')
            self.assertEqual(job['state'], 'SUCCEEDED', {'job_id': job['job_id'], 'state': job['state'], 'runner': job.get('runner')})
            self.assertFalse(job['reservation_active'])
            self.assertEqual(job['allocation']['code_digest_kind'], 'FILE_BYTES')
            artifact = Path(job['allocation']['code_digest_uri'])
            self.assertEqual(hashlib.sha256(artifact.read_bytes()).hexdigest(), code)
            self.assertTrue(resource_remote.validate_result(job['spec'], job['runner']))
            resource_graph.graph_for_job(job)
            print(json.dumps({'template': template, 'job_id': job['job_id'], 'state': job['state'],
                'reservation_active': job['reservation_active'], 'artifact_evidence': 'FILE_BYTES'}), flush=True)


if __name__ == '__main__': unittest.main()
