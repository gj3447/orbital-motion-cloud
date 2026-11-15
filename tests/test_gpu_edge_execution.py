import gzip
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import windows_job as w, edge_owner as e, windows_owner


class GPUAdmissionTests(unittest.TestCase):
    def test_gpu_input_validates_entrypoint_and_blocks_source_escape(self):
        value={'schema':'omc-gpu-python-bundle/1','files':{'main.py':'OMC_RESULT={}'},'entrypoint':'main.py','parameters':{}}
        self.assertEqual(w.gpu_input(json.dumps(value)),value)
        value['entrypoint']='missing.py'
        with self.assertRaises(ValueError):w.gpu_input(json.dumps(value))
        value.update(files={'../main.py':'pass'},entrypoint='../main.py')
        with self.assertRaises(ValueError):w.gpu_input(json.dumps(value))

    def test_gpu_admission_never_pools_devices_or_ignores_busy_gpu(self):
        p={'gpu':{'uuid':'gpu-a','allocator_bytes':4*1024**3,'reserve_bytes':2*1024**3}}
        device={'uuid':'gpu-a','total_bytes':8*1024**3,'used_bytes':1024**3,'utilization_percent':0}
        with patch.object(w,'gpu_status',return_value={'status':'OBSERVED','devices':[device]}):
            self.assertEqual(w.gpu_admission(p)['uuid'],'gpu-a')
        for change in ({'uuid':'gpu-other'},{'used_bytes':3*1024**3},{'utilization_percent':90}):
            with patch.object(w,'gpu_status',return_value={'status':'OBSERVED','devices':[{**device,**change}]}):
                with self.assertRaises(ValueError):w.gpu_admission(p)


class EdgeExecutionTests(unittest.TestCase):
    def test_kernel_combined_limit_required_even_when_memory_limit_is_set(self):
        def answer(n,argv,timeout=20):
            if argv[:2]==['cat','/sys/fs/cgroup/memory/omcedge.slice/memory.limit_in_bytes']:
                return f'{e.CAP}\n9223372036854771712\n50000\n100000\n32\n'.encode()
            raise AssertionError(argv)
        with patch.object(e,'grant',return_value={'reserve_bytes':4*1024**3}),patch.object(e,'query',side_effect=answer):
            with self.assertRaisesRegex(ValueError,'kernel budget'):e.observation({})

    def test_output_verification_rejects_partial_or_wrong_data(self):
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory);data=b'node observation\n';(p/'input').write_bytes(data)
            (p/'stdout').write_bytes(gzip.compress(data));e.verify_output('gzip-stdin',p)
            (p/'stdout').write_bytes(gzip.compress(b'other'))
            with self.assertRaises(ValueError):e.verify_output('gzip-stdin',p)
            (p/'stdout').write_bytes(hashlib.sha256(data).hexdigest().encode()+b'  -\n');e.verify_output('sha256-stdin',p)
            (p/'stdout').write_bytes(b'incomplete')
            with self.assertRaises(ValueError):e.verify_output('sha256-stdin',p)

    def test_reconcile_selects_actual_host_and_never_reexecutes(self):
        n={'policy_sha256':'expected'}
        value={'node':'airo','run_id':'test','request':{'input_sha256':'input','program':'gzip-stdin'},
               'plan':{'candidates':[{'node':'windows','observation':{}},
                                      {'node':'airo','observation':{'owner_identity':{'policy_sha256':'expected'}}}]}}
        receipt={'termination_confirmed':False,'properties':{'Description':'OMC edge test input'}}
        with patch.object(e,'read_result',return_value=receipt),patch.object(e,'send') as send:
            result=e.reconcile(n,value,Path('.'))
            self.assertEqual(result['status'],'UNKNOWN');send.assert_not_called()


if __name__=='__main__':unittest.main()
