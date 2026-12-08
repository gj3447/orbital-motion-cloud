import base64
import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
import sys
import unittest
from unittest.mock import patch
from deploy import configure_feedback_task as feedback
from deploy.configure_feedback_task import INSTALL

class FeedbackInstallTests(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name).resolve()
  (self.root/"runs").mkdir();(self.root/"runtime").mkdir()
  self.base=self.root/"base.py";self.base.write_text("print('existing task')\n")
  self.config=self.root/"owner.json";self.policy={"enabled":True,"authority":"Dimension Walker","host_uid":"host:windows-metahumo-wsl",
   "root":str(self.root),"worker":str(self.base),"worker_sha256":self.digest(self.base.read_bytes()),
   "tasks":{"backend":"backend"},"max_memory_bytes":6442450944,"reserve_bytes":4294967296,"max_parallel":1,"custom":{"keep":True}}
  self.config.write_text(json.dumps(self.policy))
  worker=b"print('feedback task')\n"
  self.request={"config":str(self.config),"expected_policy":self.digest(self.config.read_bytes()),
   "worker":base64.b64encode(worker).decode(),"worker_sha256":self.digest(worker)}
 def digest(self,data):return hashlib.sha256(data).hexdigest()
 def observe(self, policy):
  raw=json.dumps(policy).encode();self.config.write_bytes(raw)
  node={'authority':'Dimension Walker','uid':'host:windows-metahumo-wsl','adapter':'cluster-job',
        'wsl_distribution':'OMC-CI','config':str(self.config),'policy_sha256':self.digest(raw)}
  with patch('deploy.upgrade_cluster_archive.owner_command',side_effect=lambda _,code:[sys.executable,'-B','-c',code]):
   return feedback.cluster_owner.feedback_worker_identity(node)
 def test_observer_matches_the_installed_leaf_worker_and_honors_native_override(self):
  self.install()
  policy=json.loads(self.config.read_bytes());leaf=policy['feedback_extension']['worker_sha256']
  result=self.observe(policy)
  self.assertEqual((result['worker_sha256'], result['entrypoint_sha256'], result['dispatch_mode']),
                   (leaf,policy['worker_sha256'],'FEEDBACK_EXTENSION'))
  self.assertNotEqual(leaf,policy['worker_sha256'])
  policy['task_workers']={'feedback-browser':{'path':str(self.base),'sha256':self.digest(self.base.read_bytes())}}
  direct=self.observe(policy)
  self.assertEqual(direct['dispatch_mode'],'DIRECT_TASK_WORKER')
  self.assertEqual(direct['worker_sha256'],direct['entrypoint_sha256'])
  self.assertEqual(direct['worker_sha256'],self.digest(self.base.read_bytes()))
 def test_observer_refuses_a_changed_dispatch_or_payload_even_with_an_intact_entrypoint_pin(self):
  self.install()
  policy=json.loads(self.config.read_bytes())
  original=policy['feedback_extension']
  swapped={**policy,'feedback_extension':{**original,'worker':str(self.base),'worker_sha256':self.digest(self.base.read_bytes())}}
  with self.assertRaisesRegex(ValueError,'Cannot verify'):self.observe(swapped)
  Path(original['worker']).write_bytes(b'changed after installation')
  with self.assertRaisesRegex(ValueError,'Cannot verify'):self.observe(policy)
 def install(self):
  env={}
  try:
   with patch("sys.stdin",io.StringIO(json.dumps(self.request))),contextlib.redirect_stdout(io.StringIO()):
    exec(INSTALL,env)
  finally:
   if env.get("lock"):env["lock"].close()
 def test_preserves_policy_tasks_and_dispatcher(self):
  self.install();new=json.loads(self.config.read_text())
  for key in self.policy:
   if key not in {"worker","worker_sha256","tasks"}:self.assertEqual(new[key],self.policy[key])
  self.assertEqual(new["tasks"],{"backend":"backend","feedback-browser":"feedback-browser"})
  import subprocess,sys
  for task,expected in [("backend","existing task"),("feedback-browser","feedback task")]:
   actual=subprocess.check_output([sys.executable,new["worker"],task],text=True).strip()
   self.assertEqual(actual,expected)
 def test_named_owner_must_match_the_policy_host(self):
  # Installing on the evaluation VM may not touch an owner whose policy names another host.
  self.request["host_uid"]="host:inspect-eval-01";before=self.config.read_bytes()
  with self.assertRaisesRegex(AssertionError,"Exact personal owner"):self.install()
  self.assertEqual(before,self.config.read_bytes())
  self.policy["host_uid"]="host:inspect-eval-01";self.config.write_text(json.dumps(self.policy))
  self.request["expected_policy"]=self.digest(self.config.read_bytes());self.install()
  self.assertIn("feedback-browser",json.loads(self.config.read_text())["tasks"])
 def test_active_run_prevents_any_policy_change(self):
  d=self.root/"runs"/"other";d.mkdir();(d/"run.json").write_text(json.dumps({"status":"RUNNING"}))
  before=self.config.read_bytes()
  with self.assertRaisesRegex(AssertionError,"Active"):self.install()
  self.assertEqual(before,self.config.read_bytes())
 def test_stale_policy_and_changed_base_fail_closed(self):
  self.config.write_text(self.config.read_text()+" ")
  with self.assertRaisesRegex(AssertionError,"Policy changed"):self.install()
  self.request["expected_policy"]=self.digest(self.config.read_bytes());self.base.write_text("changed")
  with self.assertRaisesRegex(AssertionError,"worker changed"):self.install()
 def test_repeat_extension_does_not_wrap_itself(self):
  self.install();first=json.loads(self.config.read_text())
  self.request["expected_policy"]=self.digest(self.config.read_bytes());self.install();second=json.loads(self.config.read_text())
  self.assertEqual(first,second)
  self.assertEqual(second["feedback_extension"]["base_worker"],str(self.base))
 def test_stage_fix_preserves_limits_and_exact_old_runner(self):
  runner=self.root/"runner.py"
  runner.write_text("def stage(p, expected, stream):\n return None\ndef status(p):\n return {'schema': 'omc-cluster-status/1', 'active': 0}\ndef main():\n ap.add_argument('--sha256');ap.add_argument('--key')\n value=stage(p,a.sha256,sys.stdin.buffer)\n")
  import inspect
  from scripts import cluster_job
  self.request['stage_source']=inspect.getsource(cluster_job.stage)
  self.policy['runner']=str(runner);self.config.write_text(json.dumps(self.policy))
  self.request.update(fix_stage_capacity=True,expected_policy=self.digest(self.config.read_bytes()),expected_runner=self.digest(runner.read_bytes()))
  before=runner.read_bytes();self.install();new=json.loads(self.config.read_text())
  self.assertEqual(runner.read_bytes(),before)
  self.assertIn('expected_bytes is None',Path(new['runner']).read_text())
  for key in ['max_memory_bytes','reserve_bytes','max_parallel','custom']:self.assertEqual(new[key],self.policy[key])

 def test_apply_refuses_pending_launches_before_owner_or_worker_install(self):
  worker=self.root/'candidate.py';worker.write_text("print('candidate')\n")
  catalog={'schema':'omc-program-catalog/1','authority':'OWNER_LOCAL_CONFIGURATION','source_refs':['test:feedback'],
   'nodes':{'wsl':{'uid':'host:wsl','physical_host_uid':'physical:wsl','adapter':'cluster-job','authority':'Dimension Walker',
                   'runner':'/owner/runner.py','python':'/usr/bin/python3','config':'/owner/owner.json','state_root':'/owner',
                   'runner_sha256':'a'*64,'python_sha256':'b'*64,'policy_sha256':'c'*64,'reserve_bytes':1024**3,'max_job_bytes':1024**3}},
   'programs':{}}
  with patch.object(feedback.launch,'load',return_value=catalog), \
       patch.object(feedback.launch,'validate',side_effect=lambda value:value), \
       patch.object(feedback,'feedback_impact',return_value={'status':'PENDING_REQUESTS','affected_waiting':['old-id'],'unsettled':[]}), \
       patch.object(feedback.cluster_owner,'query') as query, \
       patch('sys.argv',['configure_feedback_task.py','--node','wsl','--worker',str(worker),'--apply']):
   with self.assertRaisesRegex(ValueError,'stranded'):
    feedback.main()
  query.assert_not_called()

 def test_impact_only_does_not_read_worker_or_contact_owner(self):
  catalog={'schema':'omc-program-catalog/1','authority':'OWNER_LOCAL_CONFIGURATION','source_refs':['test:feedback'],
   'nodes':{'wsl':{'uid':'host:wsl','physical_host_uid':'physical:wsl','adapter':'cluster-job','authority':'Dimension Walker'}},'programs':{}}
  output=io.StringIO()
  expected={'node':'wsl','status':'PENDING_REQUESTS','affected_waiting':['old-id'],'unsettled':[]}
  with patch.object(feedback.launch,'load',return_value=catalog), \
       patch.object(feedback.launch,'validate',side_effect=lambda value:value), \
       patch.object(feedback,'feedback_impact',return_value=expected), \
       patch.object(feedback.cluster_owner,'query') as query, \
       patch('sys.argv',['configure_feedback_task.py','--node','wsl','--impact-only']), \
       contextlib.redirect_stdout(output):
   feedback.main()
  self.assertEqual(json.loads(output.getvalue()),expected)
  query.assert_not_called()
if __name__=="__main__":unittest.main()
