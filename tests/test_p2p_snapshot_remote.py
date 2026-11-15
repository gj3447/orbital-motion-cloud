"""Opt-in Dell METAHUMO native integration; creates/removes one isolated policy.

Only exact OMC research snapshot pins and a query ID cross SSH. Source/archive
bytes stay local. No service, account, SSH configuration or fleet policy changes.
"""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from scripts import p2p_snapshot_owner as owner, p2p_snapshot_authority as authority, p2p_release as release
from deploy import install_snapshot_binary as installer
from scripts import p2p_hswm_receiver as receiver, p2p_hswm_probe as snapshot
from scripts.placement import Refused


@unittest.skipUnless(os.environ.get('OMC_SNAPSHOT_REMOTE') == '1',
                     'Set OMC_SNAPSHOT_REMOTE=1 for explicit registered Dell METAHUMO native policy checks')
class RemoteOwnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.local = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.local.cleanup)
        cls.root = Path(cls.local.name)
        fleet_root = Path('/home/lagyeongjun/CD/METAHUMOTONIC_DASHBOARD')
        cls.ssh = installer.route(fleet_root, 'delltower', 'host:delltower-precision-7960')
        cls.remote_root = installer.remote(cls.ssh, 'mktemp', '-d', '--tmpdir', 'omc-native-test-XXXXXXXXXX').decode().strip()
        installer.remote_path(cls.remote_root)
        if not Path(cls.remote_root).name.startswith('omc-native-test-'):
            raise RuntimeError('Unexpected test directory')
        cls.addClassCleanup(cls.cleanup_remote)
        cls.uid = int(installer.remote(cls.ssh, 'id', '-u'))
        cls.keys = release.keygen(cls.root / 'keys')
        # The only key crossing SSH is a separately selected PUBLIC test key.
        installer.remote(cls.ssh, 'mkdir', '--', cls.remote_root + '/policy')
        installer.remote(cls.ssh, 'chmod', '755', cls.remote_root + '/policy')
        cls.remote_key = cls.remote_root + '/policy/dw.pub.der'
        installer.remote(cls.ssh, 'dd', 'of=' + cls.remote_key, 'conv=excl', 'status=none',
                         data=Path(cls.keys['public_key']).read_bytes())
        installer.remote(cls.ssh, 'chmod', '644', cls.remote_key)
        cls.bundle = cls.root / 'release'
        binary = snapshot.ROOT / '.local/bin/omc-snapshot-owner'
        release.release(binary, cls.keys['private_key'], cls.bundle)
        cls.installed = installer.install(fleet_root, 'delltower', 'host:delltower-precision-7960',
                                         cls.bundle, cls.keys['public_key'], cls.remote_key, cls.remote_root)
        cls.remote_binary = cls.installed['directory'] + '/omc-snapshot-owner'
        model_path = snapshot.ROOT / 'graph/p2p-hswm-research.json'
        model = json.loads(model_path.read_bytes())
        snapshot.node('export', '--model', model_path, '--output-dir', cls.root / 'sender')
        files = {'bundle/' + p: (cls.root / 'sender' / p).read_bytes() for p in snapshot.BUNDLE}
        files.update({'sources/' + p: (snapshot.ROOT / p).read_bytes() for p in snapshot.source_paths(model)})
        raw = snapshot.pack(files)
        cls.archive = cls.root / 'cache.zip'
        cls.archive.write_bytes(raw)
        cls.question = model['questions'][0]
        cls.pins = dict(archive_sha256=snapshot.sha(raw), size_bytes=len(raw),
                        model_sha256=snapshot.sha(files['bundle/content.json']), peer_id='PeerRemotePolicyTest')
        cls.registration = cls.root / 'owner-registration.json'
        cls.registration.write_bytes(owner.encoded({'schema': authority.SCHEMA, 'ssh_alias': 'delltower',
            'binary_path': cls.remote_binary, 'binary_sha256': cls.installed['binary_sha256'],
            'signing_key': cls.keys['private_key'], 'dw_public_key': cls.remote_key,
            'policy_directory': cls.remote_root + '/policy', 'owner_uid': cls.uid,
            'requester_uid': cls.uid, 'timeout_seconds': 10}))
        cls.registration.chmod(0o600)
        cls.selection = cls.root / 'selection'
        receiver.select(cls.selection, expected_revision=0, owner_registration=cls.registration, **cls.pins)

    @classmethod
    def remote(cls, args, stdin=None):
        return json.loads(installer.remote(cls.ssh, *args, data=stdin))

    @classmethod
    def cleanup_remote(cls):
        if hasattr(cls, 'installed'):
            installer.remove(cls.ssh, cls.installed['directory'])
        # Remove only known files from this test; unexpected content fails cleanup.
        installer.remote(cls.ssh, 'mkdir', '-p', '--', cls.remote_root + '/policy')
        installer.remote(cls.ssh, 'rm', '-f', '--', cls.remote_root + '/policy/dw.pub.der',
                         cls.remote_root + '/policy/policy.json', cls.remote_root + '/policy/.lock')
        installer.remote(cls.ssh, 'rmdir', '--', cls.remote_root + '/policy')
        installer.remote(cls.ssh, 'rmdir', '--', cls.remote_root)

    def owner_command(self, command, revision, **extra):
        args = [self.remote_binary, 'admit' if command == 'grant' else 'revoke',
                '--directory', self.remote_root + '/policy', '--expected-revision', str(revision)]
        if command == 'grant':
            now = int(time.time())
            policy = owner.validate({'schema': owner.POLICY, 'scope': owner.SCOPE, 'revision': revision + 1,
                'enabled': True, 'requester_uid': self.uid, 'snapshot': self.pins,
                'questions': [self.question['id']], 'not_before': now, 'expires_at': now + 300})
            args += ['--policy-hex', owner.encoded(policy).hex()]
        return self.remote(args)

    def read(self):
        return receiver.read(self.selection, expected_revision=1, archive=self.archive, question=self.question['id'])

    def test_actual_ssh_owner_native_read_revocation_and_policy_change(self):
        self.owner_command('grant', 0)
        value = self.read()
        self.assertEqual(value['native']['rows'], self.question['expected'])
        self.assertEqual(value['native']['replay']['atoms'], 35)
        self.assertEqual(value['transfer']['status'], 'CACHE_VERIFIED')
        self.assertEqual(value['remote_use_authority'], 'CHECKED_OWNER_QUERY_ONLY')
        self.assertEqual(value['owner_decision']['requester_uid'], self.uid)
        self.owner_command('revoke', 1)
        with patch.object(receiver, 'native_read') as native:
            with self.assertRaisesRegex(Refused, 'REVOKED'):
                self.read()
            native.assert_not_called()
        self.owner_command('grant', 2)
        original = receiver.native_read

        def read_then_revoke(*args):
            result = original(*args)
            self.owner_command('revoke', 3)
            return result

        with patch.object(receiver, 'native_read', side_effect=read_then_revoke):
            with self.assertRaisesRegex(Refused, 'REVOKED'):
                self.read()
        self.assertTrue(self.archive.exists())


if __name__ == '__main__':
    unittest.main()
