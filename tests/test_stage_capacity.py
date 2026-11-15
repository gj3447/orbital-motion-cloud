import hashlib,io,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from scripts import cluster_job as job
class StageCapacityTests(unittest.TestCase):
 def fixture(self,root):
  (root/"packages").mkdir()
  (root/"packages"/("a"*64+".tar")).write_bytes(b"x"*98)
  return {"root":str(root),"max_archive_bytes":256,"max_package_bytes":100,"disk_reserve_bytes":0}
 def stage(self,p,data,stream=None):
  with patch.object(job,"source_metadata"),patch.object(job,"maybe_maintain"),patch.object(job.os,"getuid",return_value=1000):
   return job.stage(p,hashlib.sha256(data).hexdigest(),stream or io.BytesIO(data),len(data))
 def test_small_input_fits_remaining_capacity_without_raising_limit(self):
  with tempfile.TemporaryDirectory() as d:
   p=self.fixture(Path(d));result=self.stage(p,b"x")
   self.assertEqual(result["bytes"],1);self.assertEqual(p["max_package_bytes"],100)
 def test_partial_bytes_count_and_overflow_cannot_cross_cap(self):
  class Chunks(io.BytesIO):
   def read(self,n):return super().read(1)
  with tempfile.TemporaryDirectory() as d:
   root=Path(d);p=self.fixture(root)
   with self.assertRaisesRegex(ValueError,"Package budget"):self.stage(p,b"xyz",Chunks(b"xyz"))
   self.assertEqual(sum(x.stat().st_size for x in (root/"packages").iterdir()),98)
   (root/"packages"/"failed.incoming").write_bytes(b"xx")
   with self.assertRaisesRegex(ValueError,"Package budget"):self.stage(p,b"new")
 def test_digest_mismatch_preserves_failure_without_publishing_ready(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d);p=self.fixture(root)
   with self.assertRaisesRegex(ValueError,"digest mismatch"):self.stage(p,b"x",io.BytesIO(b"y"))
   self.assertEqual(len(list((root/"packages").glob("*.tar"))),1)
   self.assertEqual(len(list((root/"packages").glob("*.incoming"))),1)
 def test_legacy_client_is_rejected_before_writing_partial_data(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d);p=self.fixture(root)
   with patch.object(job,'maybe_maintain'),self.assertRaisesRegex(ValueError,'Package budget'):
    job.stage(p,hashlib.sha256(b'x').hexdigest(),io.BytesIO(b'x'))
   self.assertFalse(list((root/'packages').glob('*.incoming')))
 def test_false_declared_length_cannot_publish_or_overrun(self):
  class Chunks(io.BytesIO):
   def read(self,n):return super().read(1)
  for data,reason in [(b'xyz','Archive/package bound'),(b'x','Declared archive size mismatch')]:
   with self.subTest(data=data),tempfile.TemporaryDirectory() as d:
    root=Path(d);p=self.fixture(root)
    with patch.object(job,'maybe_maintain'),patch.object(job,'source_metadata'),patch.object(job.os,'getuid',return_value=1000),self.assertRaisesRegex(ValueError,reason):
     job.stage(p,hashlib.sha256(data).hexdigest(),Chunks(data),2)
    self.assertLessEqual(sum(x.stat().st_size for x in (root/'packages').iterdir()),100)
    self.assertEqual(len(list((root/'packages').glob('*.tar'))),1)
if __name__=="__main__":unittest.main()
