"""Compile the small entry locally and exercise its non-executing argv gate."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from deploy.install_kv_tier import registration
from scripts import kv_tier_contract as kv
from scripts import p2p_release as release

ROOT=Path(__file__).resolve().parents[1]

class EntryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory(prefix='omc-kv-entry-test-')
        cls.binary=Path(cls.temp.name)/'entry'
        subprocess.run(['cc','-Wall','-Wextra','-Werror','-Os',str(ROOT/'native/kv_server_entry.c'),'-o',str(cls.binary)],check=True,timeout=30)
    @classmethod
    def tearDownClass(cls):cls.temp.cleanup()

    def argv(self,mode):
        p=kv.plan(registration('e'*64),'a'*32,mode);argv=kv.docker_argv(p)
        return argv[argv.index(kv.IMAGE)+1:]

    def test_both_reviewed_modes_match_compiled_gate(self):
        for mode in ('baseline','disk'):
            result=subprocess.run([str(self.binary),'--validate',*self.argv(mode)],capture_output=True,check=True,timeout=5)
            self.assertEqual(json.loads(result.stdout),{'valid':True})

    def test_changed_model_timeout_or_appended_command_is_rejected(self):
        base=self.argv('baseline')
        for args in (base+[';','sh'],[a.replace('900','0') for a in base],
                     [a.replace('/usr/bin/timeout','/bin/sh') for a in base],base[:-1]):
            self.assertNotEqual(subprocess.run([str(self.binary),'--validate',*args],capture_output=True,timeout=5).returncode,0)

    def test_diagnostic_never_starts_model_or_needs_group_membership(self):
        result=subprocess.run([str(self.binary),'--self-check'],capture_output=True,check=True,timeout=5)
        self.assertEqual(json.loads(result.stdout)['gid'],981)
        self.assertEqual(json.loads(result.stdout)['uid'],994)

    def test_separate_signed_entry_scope_and_tamper_detection(self):
        root=Path(self.temp.name);keys=release.keygen(root/'keys')
        output=root/'signed-entry'
        release.release(self.binary,keys['private_key'],output,artifact='omc-kv-entry')
        manifest,files=release.verified_release(output,keys['public_key'])
        self.assertEqual(manifest['artifact'],'omc-kv-entry')
        self.assertEqual(set(files),{'omc-kv-entry','release.json','release.sig'})
        binary=output/'omc-kv-entry';binary.write_bytes(binary.read_bytes()+b'tampered')
        with self.assertRaises(ValueError):release.verified_release(output,keys['public_key'])

if __name__=='__main__':unittest.main()
