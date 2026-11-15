import json,sys,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'scripts'))
import rebalance_gpu_owner as gpu

class Tests(unittest.TestCase):
 def readiness(self): return {'schema':'omc-gpu-readiness-observation/1','status':'OBSERVED','host_uid':'host:delltower-precision-7960','boot_id':'boot','fleet_gpu_rows':[{'uuid':gpu.UUID}]}
 def job(self,state='RUNNING',active=True):
  source={'input_inline':json.dumps({'uuid':gpu.UUID,'buffer_bytes':1048576},separators=(',',':'))}
  return {'job_id':'job','reservation_id':'reservation','run_id':'run','revision':1,'fencing_generation':1,'state':state,'reservation_active':active,'spec':{'template':gpu.TEMPLATE,'limits':{'memory_max_bytes':gpu.LIMIT},'input':source},'allocation':{'host_uid':'host:delltower-precision-7960','profile_uid':gpu.PROFILE,'devices':[{'uuid':gpu.UUID}]},'runner':{'execution_confirmed':True,'termination_confirmed':True,'receipt':{'run_id':'run','outcome':'SUCCEEDED','limits_verified':True,'input':source,'allocation_bytes':1048576}}}
 def test_held_fence_can_only_reconcile_same_run(self):
  v=gpu.inspect(self.job(),self.readiness());self.assertEqual(v['status'],'HELD_NATIVE_RESERVATION');self.assertFalse(v['commit_available']);self.assertEqual(v['next'],'RECONCILE_SAME_RUN')
 def test_success_is_released_canary_not_commit_or_migration(self):
  v=gpu.inspect(self.job('SUCCEEDED',False),self.readiness());self.assertEqual(v['status'],'EXECUTED_RELEASED');self.assertFalse(v['placement_executed']);self.assertFalse(v['commit_available'])
 def test_verified_is_an_admission_hold_not_retained_vram(self):
  v=gpu.inspect(self.job('VERIFIED',True),self.readiness());self.assertEqual(v['status'],'VERIFIED_HELD_CAPACITY');self.assertTrue(v['commit_available']);self.assertIn('NOT_RETAINED_VRAM',v['scope'])
 def test_wrong_uuid_or_unfenced_receipt_refused(self):
  j=self.job('SUCCEEDED',False);j['allocation']['devices'][0]['uuid']='GPU-wrong'
  with self.assertRaises(gpu.Refused):gpu.inspect(j,self.readiness())
  j=self.job('SUCCEEDED',False);j['runner']['receipt']['run_id']='other'
  with self.assertRaises(gpu.Refused):gpu.inspect(j,self.readiness())

 def rollback_request(self):
  return {'schema':'omc-rebalance-owner-request/1','operation':'rollback-test','fence':1,
          'phase':'rollback','idempotency_key':'rollback-test:rollback','plan_digest':'sha256:'+'a'*64,
          'adapter_uid':gpu.ADAPTER,'workload_uid':gpu.WORKLOAD,
          'source':{'host_uid':'host:source','gpu_uuid':None,'profile_uid':'source'},
          'target':{'host_uid':gpu.HOST,'gpu_uuid':gpu.UUID,'profile_uid':gpu.PROFILE}}

 def rollback_broker(self, job, returned=None):
  request=self.rollback_request(); job['owner_binding']=gpu._binding(request); calls=[]
  class Broker:
   def jobs(self): return [job]
   def owner_binding_current(self, job_id): return job
   def rollback(self, job_id, revision):
    calls.append((job_id,revision)); return returned if returned is not None else job
  return request,Broker(),calls

 def test_rollback_requires_released_native_fence_and_replays_identically(self):
  job=self.job('ROLLED_BACK',False);job['rollback_fencing_generation']=1
  request,broker,calls=self.rollback_broker(job)
  first=gpu.execute(request,broker);second=gpu.execute(request,broker)
  self.assertEqual(first,second);self.assertEqual(first['state'],'ROLLED_BACK')
  self.assertIs(first['reservation_active'],False);self.assertEqual(calls,[])

 def test_rollback_refuses_active_unknown_or_unproven_native_release(self):
  unknown=self.job('UNKNOWN',True)
  request,broker,_=self.rollback_broker(unknown)
  with self.assertRaisesRegex(gpu.Refused,'ambiguous execution'):
   gpu.execute(request,broker)
  replay_active=self.job('ROLLED_BACK',True);replay_active['rollback_fencing_generation']=1
  request,broker,_=self.rollback_broker(replay_active)
  with self.assertRaisesRegex(gpu.Refused,'release/fence'):
   gpu.execute(request,broker)
  held=self.job('RESERVED',True)
  bad=self.job('UNKNOWN',True)
  request,broker,calls=self.rollback_broker(held,bad)
  with self.assertRaisesRegex(gpu.Refused,'release/fence'):
   gpu.execute(request,broker)
  self.assertEqual(len(calls),1)
if __name__=='__main__':unittest.main()
