import copy
import importlib.util
from pathlib import Path
import unittest

from deploy import retire_kv_operation as cleanup


class RetirementTests(unittest.TestCase):
    def setUp(self):
        spec=importlib.util.spec_from_file_location('owner_kv_retire_fixture',cleanup.OWNER/'tests/test_resource_kv.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        self.profile=module.profile('disk');self.op=self.profile['operation_id']
        self.job={'job_id':'job-fixture','state':'SUCCEEDED','reservation_active':False,'run_id':'run-fixture',
                  'spec':{'service':self.profile},'runner':{'service_termination':{'confirmed':True,'proxy_confirmed':True,
                                                         'container_id':self.profile['container_id']}}}
        self.row={'Id':self.profile['container_id'],'Config':{'Labels':{'omc.operation':self.op,'omc.plan':self.profile['plan_sha256']}},
                  'State':{'Status':'exited','Pid':0,'Running':False,'Paused':False,'Restarting':False}}
        self.unit={'ActiveState':'inactive','MainPID':'0'}

    def test_used_container_requires_both_owner_and_runtime_termination(self):
        jobs=cleanup.terminal_jobs([self.job],self.op)
        self.assertEqual(cleanup.stopped(self.profile,self.row,self.unit,self.unit,jobs)['container_id'],self.profile['container_id'])
        for change in (lambda j:j.update(state='QUEUED'),lambda j:j.update(reservation_active=True),
                       lambda j:j['runner']['service_termination'].update(proxy_confirmed=False)):
            job=copy.deepcopy(self.job);change(job)
            with self.assertRaises(ValueError):cleanup.terminal_jobs([job],self.op)
        with self.assertRaises(ValueError):cleanup.stopped(self.profile,self.row,self.unit,self.unit,[])

    def test_active_proxy_or_replaced_container_is_never_stopped_or_removed(self):
        for row,unit,proxy in ((self.row,self.unit,{'ActiveState':'active','MainPID':'22'}),
                               (self.row,{'ActiveState':'active','MainPID':'0'},self.unit),
                               (dict(self.row,Id='0'*64),self.unit,self.unit)):
            with self.assertRaises(ValueError):cleanup.stopped(self.profile,row,unit,proxy,[self.job])

    def test_unused_preparation_can_be_retired_without_inventing_execution(self):
        self.row['State']['Status']='created'
        self.assertEqual(cleanup.stopped(self.profile,self.row,self.unit,self.unit,[])['state']['Status'],'created')
        with self.assertRaises(ValueError):cleanup.retire('../escape')

    def test_unreconciled_native_intent_blocks_even_an_unstarted_container(self):
        lease={'schema':'omc-kv-lease/1','operation_id':self.op,'run_id':'run-fixture',
               'status':'START_INTENT','termination_confirmed':False,'container_id':self.profile['container_id']}
        with self.assertRaises(ValueError):cleanup.terminal_native([lease],[self.job],self.op)
        lease.update(status='SUCCEEDED',termination_confirmed=True)
        self.assertEqual(cleanup.terminal_native([lease],[self.job],self.op),[lease])
        with self.assertRaises(ValueError):cleanup.terminal_native([lease],[],self.op)


if __name__=='__main__':unittest.main()
