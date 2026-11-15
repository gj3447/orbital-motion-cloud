import base64
import copy
import hashlib
import json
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

    def test_every_request_binding_mismatch_is_rejected_before_writing_output(self):
        for adapter,module in [('cluster-job',cluster_owner),('windows-job',windows_owner)]:
            node,record,raw=self.fixture(adapter)
            for field in record['native_request_binding']['expected']:
                with self.subTest(adapter=adapter,field=field),tempfile.TemporaryDirectory() as folder:
                    bad={**raw,field:0 if isinstance(raw[field],int) else 'wrong'}
                    with patch.object(module,'query',return_value=bad),self.assertRaises(ValueError):
                        module.reconcile(node,copy.deepcopy(record),Path(folder))
                    self.assertFalse((Path(folder)/'stdout').exists())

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
