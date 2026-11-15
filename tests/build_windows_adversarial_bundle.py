"""Build a source-pinned policy audit for the existing personal Windows owner.

No dispatch. POSIX lock/publication ports are explicitly mocked; the directory
symlink case is excluded. This is not a Windows or POSIX isolation test.
"""
from pathlib import Path
import hashlib
import json

ROOT=Path(__file__).resolve().parents[1]
SOURCES=[
 'scripts/program_launch.py','scripts/placement.py','scripts/execution_observation.py',
 'scripts/fleet_nodes.py','scripts/metahumo_native.py','scripts/windows_owner.py',
 'scripts/cluster_owner.py','scripts/cluster_job.py','scripts/resource_selection.py',
 'scripts/execution_plan.py','scripts/execution_contract.py','scripts/execution_variants.py',
 'research/k01_workload_contract/workload.py','tests/test_program_launch.py',
 'tests/test_resource_selection.py','tests/adversarial_hardcoding.py']


def main():
    files={p:(ROOT/p).read_bytes().decode('utf-8') for p in SOURCES}
    assert all('\r' not in value for value in files.values()),'Source newline policy needs explicit review'
    pins={p:hashlib.sha256(value.encode()).hexdigest() for p,value in files.items()}
    for name in ['scripts/__init__.py','tests/__init__.py','research/__init__.py','research/k01_workload_contract/__init__.py']:
        files[name]=''
    contract=(ROOT/'research/k01_workload_contract/contract.json').read_bytes()
    harness='''import hashlib,io,json,sys,tempfile,types,unittest
from pathlib import Path
from unittest.mock import patch
PINS = '''+repr(pins)+'''
CONTRACT = '''+repr(contract)+'''
# Windows owner extracts text with platform newlines. Restore and verify exact
# original LF bytes before importing any audited production module.
for name,expected in PINS.items():
 p=Path(name);p.write_bytes(p.read_text(encoding='utf-8').encode('utf-8'))
 assert hashlib.sha256(p.read_bytes()).hexdigest()==expected,name
Path('research/k01_workload_contract/contract.json').write_bytes(CONTRACT)
def unavailable(*args,**kwargs):raise AssertionError('POSIX operation outside portable audit scope')
for name in ('fcntl','pwd','resource'):
 module=types.ModuleType(name);module.__getattr__=unavailable
 if name=='fcntl':
  module.LOCK_EX=1;module.LOCK_NB=2;module.LOCK_UN=4;module.flock=unavailable
 sys.modules[name]=module
temp=Path.cwd()/'audit-temp';temp.mkdir();tempfile.tempdir=str(temp)
from tests import adversarial_hardcoding as cases
from scripts import program_launch as launch
def portable_publication(path,value):
 Path(path).parent.mkdir(parents=True,exist_ok=True)
 Path(path).write_bytes(json.dumps(value,sort_keys=True).encode())
class AuditBundle(unittest.TestCase):
 def test_portable_policy_contracts(self):
  case_type=cases.AdversarialRoutingTests
  names=unittest.defaultTestLoader.getTestCaseNames(case_type)
  names.remove('test_run_directory_symlink_cannot_write_outside_run_root')
  suite=unittest.TestSuite(case_type(name) for name in names)
  with patch.object(launch.fcntl,'flock',return_value=None),patch.object(launch,'atomic',side_effect=portable_publication):
   result=unittest.TextTestRunner(verbosity=2).run(suite)
  print(json.dumps({'schema':'omc-adversarial-observation/1','scope':'PORTABLE_POLICY_ONLY',
    'tests':result.testsRun,'failures':len(result.failures),'errors':len(result.errors),
    'failed_tests':[test.id() for test,_ in result.failures],
    'error_tests':[test.id() for test,_ in result.errors],
    'mocked_ports':['POSIX flock','atomic state publication','owner observations and effects'],
    'not_tested':['POSIX path containment','real remote cancellation','kernel isolation'],
    'production_source_sha256':PINS},ensure_ascii=False))
  self.assertTrue(result.wasSuccessful(),'Adversarial contract violations were observed; inspect inner cases')
'''
    files['test_windows_adversarial_audit.py']=harness
    raw=json.dumps({'schema':'omc-python-test-bundle/1','files':files,'tests':['test_windows_adversarial_audit']}).encode()
    assert len(raw)<=1024**2
    out=ROOT/'.local/audit/hardcoding-windows.json';out.parent.mkdir(parents=True,exist_ok=True)
    out.write_bytes(raw);out.chmod(0o600)
    print(json.dumps({'path':str(out),'bytes':len(raw),'source_files':len(SOURCES),
                      'sha256':hashlib.sha256(raw).hexdigest(),'dispatch':False}))


if __name__=='__main__':main()
