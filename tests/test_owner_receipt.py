import base64
import copy
import hashlib
import json
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import cluster_owner,windows_owner,owner_receipt


class ReceiptBindingTests(unittest.TestCase):
    def fixture(self,adapter):
        identity={'host_uid':'host:test','policy_sha256':'a'*64,'runner_sha256':'b'*64,'python_sha256':'c'*64}
        node={'uid':'host:test',**{k:v for k,v in identity.items() if k!='host_uid'}}
        request={'key':'job','task':'python','memory_bytes':128*1024**2,'timeout_seconds':60,
                 'policy_sha256':'a'*64,'runner_sha256':'b'*64}
        if adapter=='cluster-job':request.update(archive_sha256='d'*64,revision='e'*40,input_sha256='f'*64)
        else:request.update(input_base64=base64.b64encode(b'input').decode(),output_limit=1024)
        input_sha='f'*64 if adapter=='cluster-job' else hashlib.sha256(b'input').hexdigest()
        binding=owner_receipt.bind(node,request,input_sha,adapter)
        # Construct the native protocol independently from the binding output.
        raw={**identity,'key':'job','task':'python','input_sha256':input_sha,
             'request_sha256':hashlib.sha256(json.dumps(request,sort_keys=True,separators=(',',':')).encode()).hexdigest(),
             'status':'SUCCEEDED','returncode':0}
        if adapter=='cluster-job':raw.update(archive_sha256='d'*64,revision='e'*40,memory_bytes=128*1024**2,timeout_seconds=60,stdout='ok',stderr='')
        else:raw.update(memory_limit_bytes=128*1024**2,active_processes_after=0,stdout_base64=base64.b64encode(b'ok').decode(),stderr_base64='')
        record={'run_id':'job','node':'node','status':'UNKNOWN','request':{'input_sha256':input_sha},
                'plan':{'candidates':[{'node':'node','observation':{'owner_identity':identity}}]},'native_request_binding':binding}
        return node,record,raw

    def test_terminal_recovery_matches_exact_task_request_and_limits(self):
        for adapter,module in [('cluster-job',cluster_owner),('windows-job',windows_owner)]:
            with self.subTest(adapter=adapter),tempfile.TemporaryDirectory() as folder:
                node,record,raw=self.fixture(adapter)
                with patch.object(module,'query',return_value=raw):
                    result=module.reconcile(node,record,Path(folder))
                self.assertEqual(result['status'],'SUCCEEDED');self.assertEqual((Path(folder)/'stdout').read_text(),'ok')

    def test_updated_wsl_reader_must_reconcile_the_original_terminal_receipt(self):
        node, record, receipt = self.fixture('cluster-job')
        host = 'host:windows-metahumo-wsl'
        original = record['plan']['candidates'][0]['observation']['owner_identity']
        original['host_uid'] = receipt['host_uid'] = record['native_request_binding']['expected']['host_uid'] = host
        node.update(uid=host, python_sha256='1'*64, policy_sha256='2'*64, ssh=['test-host'],
                    wsl_distribution='OMC-CI', python='/usr/bin/python3', runner='/worker', config='/policy')
        reader = {'host_uid': host, **{k: node[k] for k in ('python_sha256', 'policy_sha256', 'runner_sha256')}}
        released = {'confirmed': True, 'cgroup_empty': True,
                    'unit': {'LoadState': 'loaded', 'ActiveState': 'inactive', 'MainPID': '0'}}
        receipt.update(current_owner=reader, enforcement='SYSTEMD_CGROUP', termination=released)

        def recover(directory, changes):
            reply = {**receipt, **changes}
            transport = subprocess.CompletedProcess([], 0, json.dumps(reply).encode(), b'')
            with patch.object(cluster_owner.subprocess, 'run', return_value=transport):
                return cluster_owner.reconcile(node, copy.deepcopy(record), directory)

        failures = [
            {'current_owner': original}, {'policy_sha256': reader['policy_sha256']},
            {'request_sha256': '9'*64}, {'key': 'different-id'}, {'returncode': 5},
            {'termination': None}, {'termination': {**released, 'confirmed': False}},
            {'termination': {**released, 'cgroup_empty': False}},
            {'termination': {**released, 'unit': {'LoadState': 'loaded', 'ActiveState': 'active', 'MainPID': '42'}}},
        ]
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            for changes in failures:
                with self.subTest(changes=changes), self.assertRaises(ValueError):
                    recover(directory, changes)
                self.assertEqual(list(directory.iterdir()), [])
            self.assertEqual(recover(directory, {'status': 'RUNNING'})['status'], 'UNKNOWN')
            self.assertEqual(list(directory.iterdir()), [])
            self.assertEqual(recover(directory, {})['status'], 'SUCCEEDED')
            self.assertEqual((directory/'stdout').read_text(), 'ok')
            reboot = {'confirmed': True, 'method': 'BOOT_CHANGED_AND_UNIT_ABSENT',
                      'previous_boot_id': '12345678-1234-1234-1234-123456789abc',
                      'current_boot_id': '87654321-1234-1234-1234-123456789abc', 'unit': {'LoadState': 'not-found'}}
            stopped = recover(directory, {'status': 'FAILED', 'reason': 'HOST_REBOOT', 'effect_status': 'UNKNOWN',
                                          'termination': reboot, 'boot_id': reboot['previous_boot_id']})
            self.assertEqual((stopped['status'], stopped['owner_receipt']['effect_status']), ('FAILED', 'UNKNOWN'))

    def test_every_request_binding_mismatch_is_rejected_before_writing_output(self):
        for adapter,module in [('cluster-job',cluster_owner),('windows-job',windows_owner)]:
            node,record,raw=self.fixture(adapter)
            for field in record['native_request_binding']['expected']:
                with self.subTest(adapter=adapter,field=field),tempfile.TemporaryDirectory() as folder:
                    bad={**raw,field:0 if isinstance(raw[field],int) else 'wrong'}
                    with patch.object(module,'query',return_value=bad),self.assertRaises(ValueError):
                        module.reconcile(node,copy.deepcopy(record),Path(folder))
                    self.assertFalse((Path(folder)/'stdout').exists())

    def test_same_terminal_job_preserves_native_streams_and_rejects_changed_replies(self):
        node, record, raw = self.fixture('cluster-job')
        raw.update(stdout='기록\r\n', stderr='')
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            def recover(saved, reply):
                with patch.object(cluster_owner, 'query', return_value=reply):
                    return cluster_owner.reconcile(node, copy.deepcopy(saved), directory)
            saved = recover(record, raw)
            digests = {name: hashlib.sha256(raw[name].encode()).hexdigest() for name in ('stdout', 'stderr')}
            self.assertEqual(saved['owner_output_sha256'], digests)
            self.assertEqual([saved[name+'_sha256'] for name in digests], list(digests.values()))
            (directory/'stderr').unlink()
            self.assertEqual(recover(saved, raw)['owner_output_sha256'], digests)
            self.assertEqual((directory/'stderr').read_bytes(), b'')
            for change in ({'stdout':'other'}, {'status':'RUNNING'}, {'status':'FAILED','returncode':7}):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    recover(saved, {**raw, **change})
            self.assertEqual((directory/'stdout').read_bytes(), raw['stdout'].encode())
            unavailable = recover(record, {**raw, 'missing_output_files':['stderr']})
            self.assertNotIn('stderr', unavailable['owner_output_sha256'])
            self.assertNotIn('stderr_sha256', unavailable)

    def test_reply_loss_can_use_adapter_binding_without_legacy_coordinator_field(self):
        for adapter,module in [('cluster-job',cluster_owner),('windows-job',windows_owner)]:
            with tempfile.TemporaryDirectory() as folder:
                node,record,raw=self.fixture(adapter);binding=record.pop('native_request_binding')
                owner_receipt.persist(Path(folder),binding)
                with patch.object(module,'query',return_value=raw):
                    self.assertEqual(module.reconcile(node,record,Path(folder))['status'],'SUCCEEDED')

    def test_unknown_legacy_intent_cannot_be_invented_from_response(self):
        for adapter,module in [('cluster-job',cluster_owner),('windows-job',windows_owner)]:
            with tempfile.TemporaryDirectory() as folder:
                node,record,raw=self.fixture(adapter);record.pop('native_request_binding')
                with patch.object(module,'query',return_value=raw),self.assertRaisesRegex(ValueError,'binding unavailable'):
                    module.reconcile(node,record,Path(folder))

    def test_malformed_or_excessive_output_does_not_write_partial_results(self):
        for adapter,module in [('cluster-job',cluster_owner),('windows-job',windows_owner)]:
            with tempfile.TemporaryDirectory() as folder:
                node,record,raw=self.fixture(adapter)
                record['native_request_binding']['output_limit']=4
                if adapter=='cluster-job':raw['stderr']='가나다'
                else:raw['stderr_base64']=base64.b64encode(b'overflow').decode()
                with patch.object(module,'query',return_value=raw),self.assertRaises(ValueError):module.reconcile(node,record,Path(folder))
                self.assertFalse((Path(folder)/'stdout').exists())


if __name__=='__main__':unittest.main()
