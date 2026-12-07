import gzip
import hashlib
import itertools
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import ExitStack, closing
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from deploy import archive_eval_cache as cache, relocate_cold_tree as cold
from scripts import launch_pool, program_launch as launch, resource_judgment as model


class RecoveryFlowTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(cold.guest_backup,'probe',return_value={'status':'CLEAR'}))
        self.enterContext(patch.object(cold.guest_backup,'mutation_guard',side_effect=lambda *a:ExitStack()))

    def test_native_domain_priority_and_unknowns(self):
        for backup, known, changed, pending, observed, lack, stalled in itertools.product((False,True), repeat=7):
            decision = model.verdict('recovery_flow', dict(backup_active=backup,guest_observed=known,interpreter_changed=changed,pending=pending,observed=observed,
                                                            shortfall=lack,stalled=stalled))
            expected = ('WAIT_FOR_BACKUP' if backup else 'HOLD_GUEST_UNAVAILABLE' if not known else 'VERIFY_SIGNED_RUNTIME' if changed else 'RECONCILE_SAME_OPERATION' if pending else 'HOLD_UNOBSERVED' if not observed
                        else 'TARGET_SATISFIED' if not lack else 'HOLD_NO_PROGRESS' if stalled
                        else 'EVALUATE_OWNER_STEP')
            self.assertEqual(decision,expected)
        for sample in ({}, {'retained':-1,'limit':10}, {'retained':True,'limit':10}):
            self.assertEqual(model.recovery_decision(model.retained_shortfall(sample,4)), 'HOLD_UNOBSERVED')
        self.assertEqual(model.recovery_decision(model.retained_shortfall({'limit':10,'retained':6},4)), 'TARGET_SATISFIED')

    def test_healthy_pool_reconciles_redirect_but_does_not_publish_an_unstarted_move(self):
        catalog={'nodes':{'pve':{'observed_pool':{'pool_uuid':'pool'}}}}
        sample={'pools':{'pool':{'status':'OBSERVED','reason':None}}}
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'source'; target=Path(d)/'target';target.mkdir()
            path.mkdir()
            original={'status':'VERIFIED','source_dev':path.stat().st_dev,'source_inode':path.stat().st_ino}
            mounted=Mock();mounted.is_mount.return_value=True
            with patch.object(launch,'load',return_value=catalog), patch.object(launch,'validate',return_value=catalog), \
                 patch.object(launch_pool,'status',return_value=sample), patch.object(cold,'COLD',mounted), \
                 patch.object(cold,'mount_binding',return_value=Path(d)), patch.object(cold,'pending_relocations',
                     return_value=[(path,original)]), patch.object(cold,'relocate') as effect:
                self.assertEqual(cold.cycle(None,True)['status'],'HOLD_BEFORE_SWITCH')
                effect.assert_not_called()
                path.rmdir();path.symlink_to(target)
                cold.cycle(None,True)
                effect.assert_called_once_with(path,True)

    def test_restart_preserves_copy_without_native_intent_and_uses_bound_resume_otherwise(self):
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d);data=b'sealed bytes';sha=hashlib.sha256(data).hexdigest()
            (folder/(sha+'.tar.gz')).write_bytes(gzip.compress(data))
            receipt=folder/(sha+'.json')
            record={'node':cache.OWNER,'entry':'runtime-'+'a'*20,'sha256':sha,'archive':sha+'.tar.gz',
                    'policy_sha256':'pin','status':'VERIFIED_COPY'}
            for intent in (False,True):
                with self.subTest(intent=intent):
                    launch.atomic(receipt,record)
                    echo={'entry':record['entry'],'sha256':sha}
                    responses=[json.dumps({**echo,'intent':intent}).encode(),json.dumps({**echo,'status':'ARCHIVED'}).encode()]
                    with patch.object(cache,'remote',side_effect=lambda node,mode,**kw:mode) as remote, \
                         patch.object(cache.subprocess,'check_output',side_effect=responses):
                        phase=cache.reconcile_copy({'policy_sha256':'pin'},folder,receipt,record)
                    self.assertEqual(phase,'ARCHIVED' if intent else 'COPY_ONLY')
                    self.assertEqual(json.loads(receipt.read_bytes())['status'],phase)
                    self.assertEqual([c.args[1] for c in remote.call_args_list],
                                     ['retirement-intent','resume-retire'] if intent else ['retirement-intent'])
            launch.atomic(receipt,record)
            with patch.object(cache,'remote') as effect:
                with self.assertRaisesRegex(ValueError,'policy changed'):
                    cache.reconcile_copy({'policy_sha256':'foreign'},folder,receipt,record)
                (folder/(sha+'.tar.gz')).write_bytes(gzip.compress(b'bad'))
                with self.assertRaisesRegex(ValueError,'archive changed'):
                    cache.reconcile_copy({'policy_sha256':'pin'},folder,receipt,record)
                effect.assert_not_called()
            self.assertEqual(json.loads(receipt.read_bytes())['status'],'VERIFIED_COPY')

    def test_native_lost_reply_does_not_retire_recreated_cache(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);store=root/'workspace/cache/hoh-acceptance';store.mkdir(parents=True)
            name='runtime-'+'a'*20
            src=store/name;src.mkdir();(src/'bundle.json').write_bytes(b'old')
            runner=root/'runner.py';runner.touch()
            policy={'enabled':True,'root':str(root),'host_uid':'host:inspect-eval-01','cache_root':str(store.parent),
                    'runner':str(runner),'python_sha256':hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest()}
            raw=json.dumps(policy).encode();(root/'owner.json').write_bytes(raw)
            code=cache.REMOTE.replace("pathlib.Path('/var/lib/omc-hoh-worker')","pathlib.Path(sys.argv[2])")
            def call(mode, **args):
                req={'policy':hashlib.sha256(raw).hexdigest(),'runner':hashlib.sha256(b'').hexdigest(),
                     'mode':mode,'name':name,**args}
                return subprocess.run([sys.executable,'-I','-c',code,json.dumps(req),d],capture_output=True,check=False)
            download=store.parent/'native-npm/_cacache'
            (download/'content-v2').mkdir(parents=True);(download/'index-v5').mkdir()
            (download/'content-v2/blob').write_text('rebuildable')
            unrelated=store.parent/'private/_cacache'
            (unrelated/'content-v2').mkdir(parents=True);(unrelated/'index-v5').mkdir()
            listing=json.loads(call('list').stdout)
            self.assertIn('cache/native-npm/_cacache',listing)
            self.assertNotIn('cache/private/_cacache',listing)
            self.assertNotEqual(call('copy',name='cache/private/_cacache').returncode,0)
            copy=call('copy',name='cache/native-npm/_cacache')
            self.assertEqual(copy.returncode,0,copy.stderr)
            self.assertEqual(call('retire',name='cache/native-npm/_cacache',
                                  sha256=hashlib.sha256(copy.stdout).hexdigest()).returncode,0)
            self.assertFalse(download.exists());self.assertTrue(unrelated.is_dir())
            first=call('copy');self.assertEqual(first.returncode,0,first.stderr)
            sha=hashlib.sha256(first.stdout).hexdigest()
            self.assertFalse(json.loads(call('retirement-intent',sha256=sha).stdout)['intent'])
            self.assertNotEqual(call('resume-retire',sha256=sha).returncode,0)
            self.assertTrue(src.is_dir())
            retired=call('retire',sha256=sha)
            self.assertEqual(retired.returncode,0,retired.stderr)
            self.assertFalse(src.exists())
            self.assertEqual(json.loads((root/('cold-cache-'+sha+'.json')).read_bytes())['status'],'ARCHIVED')
            src.mkdir();(src/'bundle.json').write_bytes(b'new generation')
            again=call('resume-retire',sha256=sha)
            self.assertEqual(again.returncode,0,again.stderr)
            self.assertEqual((src/'bundle.json').read_bytes(),b'new generation')

    def test_restart_after_switch_and_before_source_retirement(self):
        # Real SQLite file, rsync, hashes, atomic rename and local receipts. Only the host probes are fixtures.
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            root=Path(tmp)
            legacy=root/'legacy';dest=root/'cold';legacy.mkdir();dest.mkdir()
            source=legacy/'tmp12345678';sub=source/'tmpabcdefgh';sub.mkdir(parents=True)
            dbfile=sub/'s.sqlite'
            with closing(sqlite3.connect(dbfile)) as db, db:
                for table in ('adaptive_atoms','adaptive_events','adaptive_heads','adaptive_graphs'):
                    db.execute('CREATE TABLE '+table+' (id INTEGER)')
            ago=time.time()-2*86400
            for p in (dbfile,sub,source):os.utime(p,(ago,ago))
            stack.enter_context(patch.object(cold,'LEGACY',legacy))
            stack.enter_context(patch.object(cold,'SYSTEM_ROOT',root))
            stack.enter_context(patch.object(cold,'mount_binding',return_value=dest))
            stack.enter_context(patch.object(cold,'audit_open'))
            stack.enter_context(patch.object(cold,'COLD',Mock(is_mount=lambda:True)))
            catalog={'nodes':{'pve':{'observed_pool':{'pool_uuid':'pool'}}}}
            stack.enter_context(patch.object(launch,'load',return_value=catalog))
            stack.enter_context(patch.object(launch,'validate',return_value=catalog))
            stack.enter_context(patch.object(launch_pool,'status',return_value={
                'pools':{'pool':{'reason':None,'status':'OBSERVED'}}}))
            with patch.object(cold,'exchange',side_effect=OSError('before switch')), self.assertRaises(OSError):
                cold.relocate(source,True)
            receipt=next(dest.glob('*/receipt.json'))
            self.assertEqual(json.loads(receipt.read_bytes())['status'],'VERIFIED')
            self.assertEqual(cold.cycle(None,True)['status'],'HOLD_BEFORE_SWITCH')
            self.assertFalse(source.is_symlink())
            with patch.object(cold.shutil,'rmtree',side_effect=OSError('after switch')), self.assertRaises(OSError):
                cold.relocate(source,True)
            self.assertTrue(source.is_symlink())
            self.assertEqual(json.loads(receipt.read_bytes())['status'],'RETIRING')
            finished=cold.cycle(None,True)
            self.assertEqual(finished['status'],'RELOCATED')
            self.assertEqual(cold.relocate(source,True),finished)
            self.assertTrue(dbfile.is_file())
            self.assertFalse(any(legacy.glob('.omc-cold-*')))

    def test_physical_effect_requires_a_later_comparable_sample(self):
        with tempfile.TemporaryDirectory() as d:
            area=Path(d);source=cold.LEGACY/'tmp12345678';uid='test-pool'
            slot=area/hashlib.sha256(os.fsencode(source)).hexdigest();slot.mkdir();(slot/'lock').touch()
            receipt=slot/'receipt.json'
            baseline={'pool_uuid':uid,'capacity_bytes':100,'used_bytes_estimate':90,'observed_at':10}
            original={'schema':'omc-cold-tree/1','status':'RELOCATED','source':str(source),
                      'destination':str(slot/'payload'),'pool_before':baseline,'finished_at':12}
            launch.atomic(receipt,original)
            pressure={'status':'PRESSURE','reason':'POOL_DISK_HEADROOM'}
            self.assertEqual(cold.effect_readback(area,uid,{**baseline,**pressure,'observed_at':12},True)['status'],
                             'AWAITING_PHYSICAL_SAMPLE')
            self.assertEqual(json.loads(receipt.read_bytes()),original)
            sample={**baseline,**pressure,'observed_at':13}
            self.assertEqual(cold.effect_readback(area,uid,{**sample,'capacity_bytes':200},False)['status'],
                             'CAPACITY_CHANGED')
            self.assertEqual(cold.effect_readback(area,uid,sample,False)['recovery_step'],'HOLD_NO_PROGRESS')
            observed=cold.effect_readback(area,uid,{**sample,'used_bytes_estimate':83},True)
            self.assertEqual(observed['net_pool_bytes_released'],7)
            self.assertEqual(json.loads(receipt.read_bytes())['pool_readback'],observed)
            self.assertIsNone(cold.effect_readback(area,uid,sample,True))

    def test_no_progress_stops_before_a_second_archive(self):
        catalog={'nodes':{cache.OWNER:{'uid':'host:'+cache.OWNER,'ssh':[cache.OWNER],'authority':'Dimension Walker'}},
                 'programs':{'hoh-ci-acceptance':{'max_disk_bytes':4}}}
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            stack.enter_context(patch.object(launch,'load',return_value=catalog))
            stack.enter_context(patch.object(launch,'validate',return_value=catalog))
            stack.enter_context(patch.object(cache.cluster_owner,'query'))
            stack.enter_context(patch.object(cache,'settle_pending',return_value={'pending':[]}))
            stack.enter_context(patch.object(cache,'mount_binding',return_value=Path(tmp)))
            stack.enter_context(patch('deploy.share_eval_browsers.execute',return_value=[]))
            stack.enter_context(patch.object(cache,'remote',side_effect=lambda n,mode:mode))
            stack.enter_context(patch.object(cache.subprocess,'check_output',side_effect=lambda cmd,**kw:
                b'{"limit":10,"retained":9}' if cmd=='measure' else b'["one","two"]'))
            save=stack.enter_context(patch.object(cache,'save_entry',return_value={'bytes':1}))
            result=cache.archive(None,True)
            self.assertEqual(result['status'],'HOLD_NO_PROGRESS')
            save.assert_called_once()

    def test_verified_receipt_is_settled_even_when_new_request_fits(self):
        catalog={'nodes':{cache.OWNER:{'authority':'Dimension Walker','uid':'host:'+cache.OWNER,'ssh':[cache.OWNER]}},
                 'programs':{'hoh-ci-acceptance':{'max_disk_bytes':4}}}
        with patch.object(launch,'load',return_value=catalog), patch.object(launch,'validate',return_value=catalog), \
             patch.object(cache.cluster_owner,'query'), patch.object(cache,'remote',return_value=[]), \
             patch.object(cache.subprocess,'check_output',return_value=b'{"retained":1,"limit":10}'), \
             patch.object(cache,'settle_pending',side_effect=[{'pending':['old']},{'pending':[]}]) as pending, \
             patch.object(cache,'save_entry') as new:
            self.assertEqual(cache.archive(None,True)['status'],'CAPACITY_AVAILABLE')
            self.assertEqual([c.args[1] for c in pending.call_args_list],[False,True])
            new.assert_not_called()
