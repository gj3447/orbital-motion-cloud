import unittest
import tempfile
from pathlib import Path
from deploy import install_kv_tier as deploy
from scripts import kv_tier_contract as kv

class InstallKVTests(unittest.TestCase):
    def test_registration_replay_never_replaces_different_or_indirect_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'operation.json';deploy.immutable(path,b'first')
            deploy.immutable(path,b'first')
            with self.assertRaises(ValueError):deploy.immutable(path,b'different')
            self.assertEqual(path.read_bytes(),b'first')
            self.assertEqual(path.stat().st_nlink,1)
            link=Path(tmp)/'link.json';link.symlink_to(path)
            with self.assertRaises(ValueError):deploy.immutable(link,b'first')

    def test_root_unit_is_single_container_bounded_and_not_enabled(self):
        p=kv.plan(deploy.registration('f'*64),'a'*32,'baseline')
        raw=deploy.unit_text(p,'b'*64).decode()
        self.assertIn('RuntimeMaxSec=900\n',raw)
        self.assertIn('ExecStopPost=/usr/bin/docker stop --time 10 '+'b'*64+'\n',raw)
        self.assertIn('MemoryMax=128M\nMemorySwapMax=0',raw)
        self.assertNotIn('[Install]',raw)
        self.assertNotIn('Restart=always',raw)
        with self.assertRaises(ValueError):deploy.unit_text(p,'name; command')

    def test_rules_grant_only_exact_existing_profiles(self):
        p=kv.plan(deploy.registration('f'*64),'a'*32,'disk')
        profile={'schema':'omc-kv-service/2','mode':'disk','service_uid':'omc:service:kv:'+'a'*32+':disk',
                 'container_id':'b'*64,'unit':p['container_name']+'.service','unit_sha256':'c'*64,
                 'proxy_unit':p['container_name']+'-proxy.service','proxy_unit_sha256':'1'*64,'backend_socket':p['backend_socket'],
                 'socket':p['socket'],'disk_path':p['directory']+'/disk','model_id':p['served_model'],
                 'model_root':p['model_path'],'plan_sha256':p['plan_sha256'],'metadata_sha256':'d'*64,
                 'operation_id':'a'*32,'disk_budget_bytes':2<<30,'entry_sha256':'f'*64}
        rules=deploy.sudo_rules({'disk':profile}).decode()
        self.assertEqual(len(rules.splitlines()),8)
        self.assertNotIn('*',rules);self.assertNotIn('docker run',rules);self.assertNotIn('docker exec',rules)
        self.assertNotIn('/bin/sh',rules);self.assertIn('start --no-block '+profile['unit'],rules)

    def test_proxy_uses_host_namespace_and_stops_with_model(self):
        p=kv.plan(deploy.registration('f'*64),'a'*32,'baseline')
        relay=deploy.proxy_unit_text(p).decode();model=deploy.unit_text(p,'b'*64).decode()
        self.assertIn('User=omc-worker\nGroup=omc-worker',relay)
        self.assertIn('MemoryMax=64M\nMemorySwapMax=0',relay)
        self.assertIn('mode=0600,fork UNIX-CONNECT:'+p['backend_socket'],relay)
        self.assertNotIn('ProtectSystem=',relay);self.assertNotIn('PrivateTmp=',relay)
        self.assertNotIn('TCP',relay);self.assertNotIn('EXEC:',relay)
        self.assertIn('BindsTo='+p['container_name']+'-proxy.service',model)
        self.assertIn('ExecStopPost=/usr/bin/systemctl stop --no-block '+p['container_name']+'-proxy.service',model)

if __name__=='__main__':unittest.main()
