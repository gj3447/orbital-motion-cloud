import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from scripts import ops, ops_browser_memory as browser


RID = 'image-'+'a'*64


class Owner:
    def __init__(self, now):
        self.calls = []
        self.error = False
        self.account = {'account':'pro-1','paused':False,'ui_busy':False,'active_slots':0,
            'requests':[{'request_id':RID,'state':'COMPLETED','occupies_slot':False}]}
        self.gui = {'state':'IDLE','scan_complete':True,'ready_to_send':True,'active_slots':0,'observed_at':now}

    def call(self, path, method='GET'):
        self.calls.append((path,method))
        if path == '/v1/runtime':return {'accounts':[self.account]}
        if path.endswith('/generation'):return self.gui
        if self.error:raise ValueError('OwnerResponseUnavailable')
        return {'request_id':RID,'closed':True}


class BrowserMemoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.images = self.root/'images';self.images.mkdir()
        self.directory = self.images/'qa';self.directory.mkdir()
        self.now = time.time()
        self.output = self.directory/'image-0.png';self.output.write_bytes(b'fixture-image')
        self.record = {'schema':'image-cli-journal/v1','request_id':RID,'body_sha256':'b'*64,
            'phase':'COMPLETED','image_indices':[0], 'artifacts':[{'request_id':RID,'index':0,
                'file':str(self.output),'bytes':13,'sha256':hashlib.sha256(b'fixture-image').hexdigest()}]}
        self.journal = self.directory/'image-request.json';self.save()
        self.config = {'browser_memory':{'enabled':True,'relay_client':str(self.root/'client.json'),
            'state_path':str(self.root/'state.json'),'journal_roots':[str(self.images)],'accounts':['pro-1'],
            'min_age_seconds':30,'interval_seconds':30,'max_attempts':3,'hourly_limit':12}}
        self.owner = Owner(self.now)
        browser.initialize(self.config)
        self.coordinator=patch.object(ops,'ROOT',self.root);self.coordinator.start();self.addCleanup(self.coordinator.stop)

    def save(self):
        self.journal.write_text(json.dumps(self.record));os.utime(self.journal,(self.now-60,self.now-60))

    def step(self, apply=True, offset=0):
        self.owner.gui['observed_at']=self.now+offset
        return browser.step(self.config,apply=apply,owner=self.owner,now=self.now+offset)

    def posts(self):return [x for x in self.owner.calls if x[1]=='POST']

    def test_completed_saved_request_closed_once_and_restart_preserves_receipt(self):
        result=self.step();self.assertEqual(result['decision'],'CLEANED')
        self.assertEqual(self.posts(),[('/v1/requests/'+RID+'/images/cleanup','POST')])
        self.step(offset=31);self.assertEqual(len(self.posts()),1)
        self.assertEqual(browser.inspect(self.config)['total_attempts'],1)

    def test_dry_run_never_posts_or_changes_state(self):
        path=Path(self.config['browser_memory']['state_path']);before=path.read_bytes()
        self.assertEqual(self.step(False)['decision'],'WOULD_CLEAN')
        self.assertEqual(self.posts(),[]);self.assertEqual(path.read_bytes(),before)

    def test_active_pause_busy_unknown_accounts_are_protected(self):
        for field,value in [('active_slots',1),('paused',True),('ui_busy',True),('account','personal-main')]:
            with self.subTest(field=field):
                old=self.owner.account[field];self.owner.account[field]=value
                self.assertEqual(self.step(False)['protected_count'],1);self.owner.account[field]=old
        self.owner.account['requests'][0]['state']='UNKNOWN';self.step(False)
        self.assertEqual(self.posts(),[])

    def test_incomplete_gui_draft_or_generation_never_closes(self):
        for field,value in [('state','GENERATING'),('scan_complete',False),('ready_to_send',False),('active_slots',1)]:
            with self.subTest(field=field):
                old=self.owner.gui[field];self.owner.gui[field]=value
                self.assertEqual(self.step(False)['protected_count'],1);self.owner.gui[field]=old
        self.assertEqual(self.posts(),[])

    def test_partial_save_and_corrupt_artifact_protected(self):
        self.record['image_indices']=[0,1];self.save();self.step(False);self.assertEqual(self.posts(),[])
        self.record['image_indices']=[0];self.save();self.output.write_bytes(b'wrong-content')
        self.assertEqual(self.step(False)['protected_count'],1)

    def test_producer_lock_prevents_cleanup(self):
        (self.directory/'.image-lock').write_text('owned')
        self.assertEqual(self.step(False)['protected_count'],1);self.assertEqual(self.posts(),[])

    def test_symlink_and_foreign_artifact_paths_protected(self):
        self.output.unlink();self.output.symlink_to(self.root/'absent')
        self.assertEqual(self.step(False)['protected_count'],1)
        self.record['artifacts'][0]['file']=str(self.root/'outside.png');self.save()
        self.assertEqual(self.step(False)['protected_count'],1)

    def test_unknown_response_retries_same_id_with_durable_bound(self):
        self.owner.error=True
        for offset in [0,31,62]:self.assertEqual(self.step(offset=offset)['decision'],'OWNER_OUTCOME_UNCONFIRMED')
        self.step(offset=93)
        self.assertEqual(len(self.posts()),3)
        self.assertEqual(len({x[0] for x in self.posts()}),1)
        self.assertEqual(browser.inspect(self.config)['total_attempts'],3)

    def test_hourly_budget_and_cooldown_are_preserved(self):
        path=Path(self.config['browser_memory']['state_path']);d=json.loads(path.read_text());d['hour_attempts']=12;browser.write(path,d)
        self.assertEqual(self.step()['decision'],'HOURLY_BUDGET');self.assertEqual(self.posts(),[])
        self.assertEqual(self.step(offset=1)['decision'],'COOLDOWN')

    def test_missing_or_changed_state_cannot_reset_attempts(self):
        self.step();self.config['browser_memory']['max_attempts']=2
        with self.assertRaisesRegex(ValueError,'policy changed'):self.step(offset=31)
        with self.assertRaisesRegex(ValueError,'not reset'):browser.initialize(self.config)
        Path(self.config['browser_memory']['state_path']).unlink()
        with self.assertRaisesRegex(ValueError,'explicit initialization'):self.step(offset=31)

    def test_only_registered_roots_are_discovered(self):
        outside=self.root/'outside';outside.mkdir();(outside/'image-request.json').write_text(self.journal.read_text())
        self.assertEqual(browser.journals(self.config['browser_memory']),[self.journal])

    def test_inventory_limit_fails_before_owner_effect(self):
        for i in range(513):(self.images/str(i)).touch()
        with self.assertRaisesRegex(ValueError,'inventory bound'):self.step()
        self.assertEqual(self.posts(),[])

    def test_initialization_is_idempotent_and_never_zeroes_counters(self):
        self.step();browser.initialize(self.config)
        self.assertEqual(browser.inspect(self.config)['total_attempts'],1)

    def test_controller_can_run_browser_component_without_model_routing(self):
        config={**self.config,'routing':{'enabled':False,'servers':[]}}
        self.assertEqual(ops.controller_ready(config)['status'],'CONFIGURED')

    def test_client_requires_private_file_and_never_exposes_secret(self):
        p=Path(self.config['browser_memory']['relay_client']);p.write_text(json.dumps({'base_url':'http://127.0.0.1:1','token':'a'*40}));p.chmod(0o644)
        with self.assertRaisesRegex(ValueError,'Private'):browser.Owner(p)
        p.chmod(0o600)
        with self.assertRaisesRegex(ValueError,'OwnerResponseUnavailable'):browser.Owner(p).call('/v1/runtime')

    def test_existing_controller_invokes_browser_even_when_cache_actuator_is_stopped(self):
        config={**self.config,'routing':{'enabled':False,'servers':[]},'memory_loop':{'enabled':True,'state_path':str(self.root/'cache.json')}}
        cache={'status':'STOPPED_GUARD','decision':{'action':'HOLD','reason':'Preserved old guard'}}
        snapshot={'observed_at_epoch':self.now,'endpoints':{},'imports':{}}
        with patch('scripts.ops_memory_loop.step',return_value=cache), patch.object(ops,'inspect',return_value=snapshot), \
             patch.object(browser,'step',return_value={'status':'OBSERVED','decision':'CLEANED'}) as called:
            result=ops.loop_step(config,{'consecutive_failures':4},self.root/'routing.json',apply=True)
        called.assert_called_once();self.assertTrue(called.call_args.kwargs['apply'])
        self.assertEqual(result['browser_memory']['decision'],'CLEANED')
        self.assertEqual(result['memory_feedback']['status'],'STOPPED_GUARD')
        self.assertEqual(result['status'],'DEGRADED')


if __name__=='__main__':unittest.main()
