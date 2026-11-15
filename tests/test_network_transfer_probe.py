import importlib.util
import unittest
import subprocess,sys,time,json,hashlib
from unittest.mock import patch
import tempfile
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
from scripts import network_transfer_probe as probe

class NetworkTransferProbeTests(unittest.TestCase):
 def test_owner_summary_keeps_active_reservations_without_historical_payloads(self):
  with tempfile.TemporaryDirectory() as directory:
   owner=Path(directory); (owner/'scripts').mkdir()
   (owner/'scripts/resource_broker.py').write_text("def read_status(root):\n return {'ledger_state':'READY','observation_fresh':True,'resources':[], 'jobs':[{'reservation_active':False,'payload':'x'*3000000},{'reservation_active':True,'payload':'sensitive historical data'}]}\n")
   response=probe.owner_call(owner,'status')
   self.assertEqual(response.returncode,0,response.stderr)
   value=json.loads(response.stdout)
   self.assertLess(len(response.stdout),1024)
   self.assertEqual(value['jobs'],[{'reservation_active':False},{'reservation_active':True}])
   with self.assertRaisesRegex(RuntimeError,'active reservation'): probe.no_active(owner)

 def test_fixed_budget_and_digest_are_stable(self):
  self.assertEqual(probe.PAYLOAD_BYTES,1048576)
  self.assertEqual(probe.WARMUPS+probe.SAMPLES,4)
  self.assertEqual(probe.PAYLOAD_BYTES*2*(probe.WARMUPS+probe.SAMPLES),8<<20)
  self.assertEqual(probe.digest({"b":2,"a":1}),probe.digest({"a":1,"b":2}))

 def test_profile_failure_is_not_promoted(self):
  saved=probe.one
  try:
   probe.one=lambda *args: (_ for _ in ()).throw(RuntimeError("bad receipt"))
   row=probe.profile([],"dev_to_dgx",{"host:dev-01":"a","host:dgx":"b"},{})
  finally: probe.one=saved
  self.assertEqual(row["status"],"FAILED")
  self.assertEqual(row["samples"],[])
  self.assertEqual(row["physical_link_bandwidth"],"UNKNOWN")

 def test_native_transfer_checks_bytes_boots_and_refuses_corruption(self):
  for direction in ('dev_to_dgx','dgx_to_dev'):
   data=hashlib.shake_256(direction.encode()).digest(probe.PAYLOAD_BYTES)
   receipt={'bytes':len(data),'sha256':hashlib.sha256(data).hexdigest(),'boot_id':'B','boot_id_after':'B',
       'payload_hex':data.hex() if direction=='dgx_to_dev' else ''}
   with patch.object(probe.metahumo_native,'call',return_value=receipt) as call:
    row=probe.one([],direction,'B','B')
   self.assertTrue(row['verified']);self.assertNotIn('payload_hex',row['remote_receipt'])
   self.assertEqual(call.call_args.args[:2],('dgx','diagnostic'))
   for change in ({'sha256':'bad'},{'boot_id_after':'changed'},{'payload_hex':'00'}):
    with patch.object(probe.metahumo_native,'call',return_value=receipt|change):
     with self.assertRaises(RuntimeError): probe.one([],direction,'B','B')

 def test_native_unavailable_has_no_source_fallback_or_retry(self):
  with patch.object(probe.metahumo_native,'call',side_effect=ValueError('not granted')) as call, patch.object(probe.subprocess,'Popen') as spawn:
   row=probe.profile([],'dev_to_dgx',{'host:dev-01':'A','host:dgx':'B'}, {})
  self.assertEqual(row['status'],'FAILED');self.assertEqual(call.call_count,1);spawn.assert_not_called()

 def test_total_deadline_stops_before_transport(self):
  old=probe.RUN_DEADLINE;probe.RUN_DEADLINE=time.monotonic()-1
  try:
   with patch.object(probe.metahumo_native,'call') as call, self.assertRaises(TimeoutError):probe.one([],'dev_to_dgx','A','B')
   call.assert_not_called()
  finally:probe.RUN_DEADLINE=old

if __name__=="__main__": unittest.main()
