import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch

from deploy import eval_checkout_tier as tier


class CheckoutTierTests(unittest.TestCase):
    def test_attribution_never_counts_checkout_twice_or_charges_a_shared_package_to_each_run(self):
        def sample(source,artifacts,package,cache):
            row=dict(task='acceptance',status='SUCCEEDED',archive='same',revision='abc',
                     source_bytes=source,checkout_bytes=source,artifact_bytes=artifacts,receipt_bytes=1,other_work_bytes=0)
            return dict(schema='v1',node='test',basis='logical',observed_at=1,
                        retained=source+artifacts+1+package+cache+8,runs={'run':row},
                        categories={'packages':package+2,'other':6},packages={'same.tar':{'bytes':package}},caches={'c':cache})
        change=tier.compare(sample(5,3,4,0),sample(12,7,5,8))
        self.assertEqual(change['retained_delta'],20)
        self.assertEqual(change['run_changes'][0]['total'],11)
        self.assertEqual(change['other_delta'],0)
        self.assertEqual(change['cache_changes'],{'c':8})
        self.assertEqual(change['package_changes'],{'same.tar':1})

    def test_external_aliases_and_modified_data_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);tree=root/'source';tree.mkdir();f=tree/'plain';f.write_bytes(b'original')
            first=tier.inventory(tree,os.getuid())
            f.write_bytes(b'changed!')
            self.assertNotEqual(first['sha256'],tier.inventory(tree,os.getuid())['sha256'])
            os.link(f,root/'external')
            with self.assertRaisesRegex(ValueError,'External checkout hardlink'):tier.inventory(tree,os.getuid())
            (root/'external').unlink();(tree/'bad').symlink_to('../foreign')
            with self.assertRaisesRegex(ValueError,'Escaping'):tier.inventory(tree,os.getuid())

    def test_cutover_crash_resumes_from_receipt_and_never_removes_a_replacement(self):
        import shutil
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);root=base/'owner';cold=base/'disk'
            key='verified';src=root/'workspace/runs'/key/'source/repo';src.mkdir(parents=True)
            (src/'data').write_bytes(b'copy me')
            for n in ('snapshots','intents'):(cold/n).mkdir(parents=True)
            dest=cold/'snapshots'/('repo-'+key);shutil.copytree(src,dest)
            st=src.stat();identity={'key':key,'revision':'e'*40,'archive':'a'*64,'report_sha256':'b'*64,'finished_at':0}
            reg={'fs_uuid':'uuid'};req={'action':'publish','registration':reg,'part':'repo'}
            receipt=cold/'intents'/(key+'.json')
            tier.write(receipt,dict(schema='omc-cold-checkout/1',phase='VERIFIED',identity=identity,part='repo',
                volume='uuid',device=st.st_dev,inode=st.st_ino,verified=tier.inventory(src,os.getuid()),snapshot_uuid='subvol'))
            with patch.object(tier,'ROOT',root),patch.object(tier,'COLD',cold),patch.object(tier,'cold_binding'), \
                 patch.object(tier,'readonly',return_value=True),patch.object(tier,'snapshot_id',return_value='subvol'), \
                 patch.object(tier,'owner_lock',side_effect=lambda _:nullcontext({})),patch.object(tier,'no_readers'), \
                 patch.object(tier,'record',return_value=identity),patch.object(tier.pwd,'getpwnam',return_value=SimpleNamespace(pw_uid=os.getuid())):
                with patch.object(tier.shutil,'rmtree',side_effect=OSError('interrupted')):
                    with self.assertRaisesRegex(OSError,'interrupted'):tier.transfer(req,key)
                self.assertEqual(tier.read(receipt)['phase'],'RETIRING')
                self.assertEqual((src/'data').read_bytes(),b'copy me')
                parked=src.parent/'.omc-checkout-original';parked.rename(src.parent/'original')
                parked.mkdir()
                with self.assertRaisesRegex(ValueError,'Changed retirement'):tier.transfer(req,key)
                self.assertTrue(parked.is_dir())
                parked.rmdir();(src.parent/'original').rename(parked)
                extra=parked/'unverified';extra.write_text('preserve')
                with self.assertRaises((ValueError,FileNotFoundError)):tier.transfer(req,key)
                self.assertTrue(extra.is_file());extra.unlink()
                final=tier.transfer(req,key)
                self.assertEqual(final['phase'],'COMPLETE')
                self.assertEqual(tier.transfer(req,key),final)
                self.assertFalse(parked.exists())
                self.assertEqual(src.readlink(),dest)

    def test_source_generation_detects_same_size_same_mtime_rewrite_across_cutover(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);tree=root/'source';tree.mkdir();f=tree/'content';f.write_bytes(b'AAA')
            seed=hashlib.sha256()
            tier.inventory(tree,os.getuid(),witness=seed)
            self.assertEqual(tier.source_witness(tree),seed.hexdigest())
            parked=root/'parked';tree.rename(parked)
            self.assertEqual(tier.source_witness(parked),seed.hexdigest())
            current=parked/'content';old=current.stat()
            current.write_bytes(b'BBB');os.utime(current,ns=(old.st_atime_ns,old.st_mtime_ns))
            self.assertNotEqual(tier.source_witness(parked),seed.hexdigest())

    def test_changed_owner_and_nonconserving_baseline_are_rejected(self):
        before={'node':'host:a','basis':'per-path','schema':'v1','runs':{},'packages':{},'caches':{},
                'observed_at':1,'categories':{'other':5},'retained':5}
        with self.assertRaisesRegex(ValueError,'scope'):
            tier.compare(before,{**before,'node':'host:b'})
        with self.assertRaisesRegex(ValueError,'reconcile'):
            tier.compare(before,{**before,'retained':4})

    def test_pending_only_reconciles_multiple_interrupted_transfers_in_stable_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            cold=Path(tmp);intents=cold/'intents';intents.mkdir()
            for key,phase in [('z','COPYING'),('a','RETIRING'),('b','COMPLETE')]:
                tier.write(intents/(key+'.json'),{'identity':{'key':key},'part':'repo','phase':phase})
            with patch.object(tier,'COLD',cold),patch.object(tier,'cold_binding'), \
                 patch.object(tier,'owner_lock',side_effect=lambda _:nullcontext({})):
                plan=tier.owner({'action':'plan','registration':{},'pending_only':True})
            self.assertEqual([r['key'] for r in plan['pending']],['a','z'])
            self.assertEqual(plan['candidates'],[])

    def test_verified_hardlinked_input_uses_the_same_sealed_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);key='example';rev='1'*40
            w=root/'workspace/runs'/key;(w/'artifacts').mkdir(parents=True);(w/'source').mkdir()
            src=w/'source/native.tar.gz';dst=w/'artifacts'/('hoh-native-'+rev+'.tar.gz')
            dst.write_bytes(b'sealed');os.link(dst,src);sha=hashlib.sha256(b'sealed').hexdigest()
            d=root/'runs'/key;d.mkdir(parents=True)
            proof={'nativeArchiveSha256':sha,'manifestSha256':'a'*64,'nativeBuild':{
                'commit':rev,'manifestSha256':'a'*64,'archiveSha256':sha,'archive':str(dst),'bytes':6}}
            (d/'task-result.json').write_text(json.dumps(proof))
            with patch.object(tier,'ROOT',root):
                self.assertEqual(tier.link_artifact_input(w,{'key':key,'revision':rev}),6)
                self.assertTrue(src.is_symlink());self.assertTrue(os.path.samefile(src,dst))
                self.assertEqual(dst.read_bytes(),b'sealed')
