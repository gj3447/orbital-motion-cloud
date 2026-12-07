import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deploy import archive_eval_cache, relocate_cold_tree, renew_eval_python
from scripts import acceptance_recovery as recovery, program_launch as launch


class RecoveryTests(unittest.TestCase):
    def test_only_profiles_using_registered_interpreter_rotate(self):
        node={'python':'/usr/bin/python3','python_sha256':'a','policy_sha256':'old'}
        catalog={'nodes':{renew_eval_python.NODE:node},'programs':{}}
        for name,exe in [('ci','/usr/bin/python3'),('peer','other')]:
            catalog['programs'][name]={'profiles':{renew_eval_python.NODE:{'argv':[exe],'executable_sha256':'a'}}}
        previous=copy.deepcopy(catalog)
        with patch.object(launch,'validate',side_effect=lambda value:value):
            new=renew_eval_python.rebind(catalog,node,'b','new')
            self.assertEqual(new['programs']['ci']['profiles'][renew_eval_python.NODE]['executable_sha256'],'b')
            self.assertEqual(new['programs']['peer'],previous['programs']['peer'])
            self.assertEqual(catalog,previous)
            catalog['programs']['ci']['profiles'][renew_eval_python.NODE]['executable_sha256']='independent'
            with self.assertRaisesRegex(ValueError,'independent'):
                renew_eval_python.rebind(catalog,node,'b','new')

    def test_prior_run_and_ticket_reject_repair_before_hitting_owner(self):
        for existing,pinned in [(True,False),(False,True)]:
            with self.assertRaisesRegex(ValueError,'fresh unticketed'):
                recovery.prepare(launch.DEFAULT,name='hoh-ci-acceptance',on='inspect-eval-01',
                                 input_path=Path('unused'),existing=existing,pinned=pinned)

    def test_native_count_controls_whether_a_staged_request_needs_archiving(self):
        name='hoh-ci-acceptance';node='inspect-eval-01'
        catalog={'nodes':{node:{}},'programs':{name:{'max_disk_bytes':4}}}
        request={'revision':'a'*40,'archive_sha256':'b'*64}
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'catalog.json';inp=Path(tmp)/'input.json'
            launch.atomic(path,catalog);launch.atomic(inp,request)
            for used,expected_calls in ((5,0),(7,1)):
                responses=[json.dumps({'limit':10,'retained':used}).encode(),
                           json.dumps({'verified':True,**request}).encode()]
                with patch.object(launch,'DEFAULT',path), patch.object(launch,'validate',side_effect=lambda v:v), \
                     patch.object(recovery.cluster_owner,'query'), patch.object(archive_eval_cache,'settle_pending',return_value={'pending':[]}), \
                     patch.object(archive_eval_cache,'remote',return_value=[]), \
                     patch.object(recovery.subprocess,'check_output',side_effect=responses), \
                     patch.object(archive_eval_cache,'archive',return_value={'status':'CAPACITY_AVAILABLE','after':{'retained':4,'limit':10}}) as archive:
                    proof={}
                    self.assertEqual(recovery.prepare(path,name=name,on=node,input_path=inp,existing=False,pinned=False,evidence=proof),catalog)
                    self.assertEqual(proof['measurement'],{'limit':10,'retained':used})
                    self.assertEqual(proof['capacity_recovery'],bool(expected_calls))
                    self.assertEqual(proof['input'],request)
                    self.assertEqual(archive.call_count,expected_calls)

    def test_metadata_match_does_not_establish_verified_bytes(self):
        import os
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            for name,raw in [('a',b'one'),('b',b'two')]:
                tree=root/name
                tree.mkdir()
                entry=tree/'f'
                entry.write_bytes(raw)
                os.utime(entry,ns=(123456789,123456789))
                os.utime(tree,ns=(123456789,123456789))
            self.assertEqual(relocate_cold_tree.inventory(root/'a',content=False),
                             relocate_cold_tree.inventory(root/'b',content=False))
            self.assertNotEqual(relocate_cold_tree.inventory(root/'a',content=True),
                                relocate_cold_tree.inventory(root/'b',content=True))
            os.link(root/'a/f',root/'external')
            with self.assertRaisesRegex(ValueError,'linked'):
                relocate_cold_tree.inventory(root/'a',content=True)

    def test_automatic_recovery_is_owned_and_never_replaces_a_ready_alternate(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp); catalog=root/'catalog.json'
            with patch.object(launch,'DEFAULT',catalog):
                self.assertFalse(recovery.enrolled(catalog,'hoh-ci-acceptance',None,False,False))
                launch.atomic(root/'hoh-admission-recovery.json',recovery.ENROLLMENT)
                self.assertTrue(recovery.enrolled(catalog,'hoh-ci-acceptance',None,False,False))
                self.assertFalse(recovery.enrolled(catalog,'hoh-ci-acceptance',None,True,False))
                self.assertFalse(recovery.enrolled(catalog,'hoh-ci-acceptance','other',False,False))
        for result,expected in [
            ({'selected':'other','candidates':[]},False),
            ({'selected':'inspect-eval-01','candidates':[{'node':'inspect-eval-01','observation':{'retained_storage':{'status':'FITS'}}}]},True),
            ({'selected':'inspect-eval-01','candidates':[{'node':'inspect-eval-01','observation':{'retained_storage':{'status':'NEEDS_OWNER_MEASUREMENT'}}}]},True),
            ({'selected':None,'candidates':[{'node':'inspect-eval-01','reason':'MEMORY_RESERVE'}]},False),
            ({'selected':None,'candidates':[{'node':'inspect-eval-01','owner_admission':{'code':'INTERPRETER_CHANGED'}}]},True)
        ]:
            with patch.object(launch,'plan',return_value=result):
                self.assertEqual(recovery.candidate({},None,'auto',None),expected)

    def test_cold_cycle_requires_observed_disk_pressure(self):
        from scripts import launch_pool
        catalog={'nodes':{'pve':{'observed_pool':{'pool_uuid':'bound'}}}}
        with patch.object(launch,'load',return_value=catalog), patch.object(launch,'validate',return_value=catalog), \
             patch.object(launch_pool,'status',return_value={'pools':{'bound':{'reason':None,'status':'OBSERVED'}}}), \
             patch.object(relocate_cold_tree,'COLD') as cold, patch.object(relocate_cold_tree,'mount_binding') as mount:
            cold.is_mount.return_value=False
            self.assertEqual(relocate_cold_tree.cycle(None,True)['status'],'NO_DATA_PRESSURE')
            mount.assert_not_called()

    def test_remote_scripts_compile(self):
        for source in [renew_eval_python.UPDATE,archive_eval_cache.REMOTE]:
            compile(source,'registered_owner','exec')


if __name__=='__main__':unittest.main()
