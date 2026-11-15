import base64
import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts.dw_authority import Authority
from scripts.dw_protocol import canonical, digest, sealed


class AuthorityTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.now=1000
        self.config={'state':str(self.root),'admin_uid':1000,'workers':{'a':{'uid':9901,'gid':9901},'b':{'uid':9902,'gid':9902}}}
        self.auth=Authority(self.config,clock=lambda:self.now)
        self.cg='/user.slice/user-1000.slice/user@1000.service/app.slice/omc-managed-'+'a'*32+'.scope'
        self.path=patch('scripts.dw_authority.cgroup',return_value=self.cg);self.path.start()

    def tearDown(self):self.path.stop();self.auth.db.close();self.tmp.cleanup()

    def request(self,req,uid=1000,pid=None,fds=()):
        return self.auth.handle(req,(pid or os.getpid(),uid,uid),fds)

    def prepare(self,key='job-a',slot='a',ttl=60):
        fd=sealed(b'private sample')
        try:
            return self.request({'op':'prepare','id':key,'slot':slot,'task':'sha256','input_sha256':digest(b'private sample'),
                                 'program_sha256':digest(b''),'ttl':ttl,'classification':'DW_ONLY'},fds=[fd])[0]
        finally:os.close(fd)

    def claim(self,key='job-a'):
        value,fds=self.request({'op':'claim','id':key,'cgroup':self.cg,'launcher_pid':os.getpid(),'launcher_start':'test-start'},uid=0)
        for fd in fds:os.close(fd)
        return value

    def seal(self,job,uid=9901,**changes):
        req={'op':'seal','id':job['id'],'token':job['token'],'request_digest':job['request_digest']};req.update(changes)
        return self.request(req,uid=uid)[0]

    def test_sealed_input_and_duplicate_prepare_preserve_one_grant(self):
        first=self.prepare();second=self.prepare();self.assertEqual(first,second)
        self.now+=10;self.assertEqual(self.prepare()['expires_at'],1060)
        with self.assertRaisesRegex(ValueError,'another request'):self.prepare(ttl=61)

    def test_mutable_fd_and_foreign_principal_refused(self):
        with self.assertRaisesRegex(ValueError,'principal'):self.request({'op':'status'},uid=7777)
        fd=os.open(self.root/'plain',os.O_CREAT|os.O_RDWR,0o600);os.write(fd,b'private sample')
        try:
            with self.assertRaises((OSError,ValueError)):
                self.request({'op':'prepare','id':'x','slot':'a','task':'sha256','input_sha256':digest(b'private sample'),
                              'program_sha256':digest(b''),'ttl':60,'classification':'DW_ONLY'},fds=[fd])
        finally:os.close(fd)

    def test_authorized_ticket_verifies_but_arbitrary_message_and_uid_fail(self):
        self.prepare();job=self.claim();ticket=self.seal(job)
        body=self.root/'body';sig=self.root/'sig';pub=self.root/'pub'
        body.write_bytes(canonical(ticket['body']));sig.write_bytes(base64.b64decode(ticket['signature']));pub.write_text(self.auth.public)
        r=subprocess.run(['/usr/bin/openssl','pkeyutl','-verify','-rawin','-pubin','-inkey',str(pub),'-in',str(body),'-sigfile',str(sig)],capture_output=True)
        self.assertEqual(r.returncode,0);self.assertEqual(self.seal(job),ticket)
        with self.assertRaisesRegex(ValueError,'Cross-principal'):self.seal(job,uid=9902)
        with self.assertRaisesRegex(ValueError,'fixed task'):self.seal(job,message='sign anything')
        with self.assertRaisesRegex(ValueError,'Capability'):self.seal(job,request_digest='f'*64)
        with self.assertRaisesRegex(ValueError,'Capability'):self.seal(job,token='guessed')

    def test_revoked_and_expired_tickets_cannot_be_reused(self):
        self.prepare();job=self.claim();self.seal(job)
        self.request({'op':'revoke','id':job['id']})
        with self.assertRaisesRegex(ValueError,'inactive'):self.seal(job)
        self.prepare('job-b','b',ttl=1);other=self.claim('job-b');self.now+=2
        with self.assertRaisesRegex(ValueError,'expired'):self.seal(other,uid=9902)

    def test_only_root_can_admit_execution_or_complete(self):
        self.prepare();job=self.claim();self.seal(job)
        with self.assertRaisesRegex(ValueError,'Root isolation'):self.request({'op':'admit','id':job['id'],'isolation':{}},uid=9901)
        with self.assertRaisesRegex(ValueError,'Launcher completion'):self.request({'op':'complete','id':job['id'],'result':{}},uid=1000)

    def test_completion_requires_namespace_observation_and_correct_output(self):
        self.prepare();job=self.claim();self.seal(job);j=self.auth.get(job['id'])
        namespaces={k:'worker-'+k for k in ('mnt','net','pid','user')};parent={k:'controller-'+k for k in namespaces}
        isolation={'host_worker_uid':9901,'peer_pid':j['authorized_pid'],'peer_start':j['authorized_start'],
                   'worker_namespaces':namespaces,'controller_namespaces':parent}
        self.request({'op':'admit','id':job['id'],'isolation':isolation},uid=0)
        result={'returncode':0,'stdout':base64.b64encode((digest(b'private sample')+'\n').encode()).decode(),'stderr':'',
                'cancelled':False,'namespace':isolation,'processes_remaining':0}
        out=self.request({'op':'complete','id':job['id'],'result':result},uid=0)[0]
        self.assertEqual(out['state'],'SUCCEEDED')
        self.assertEqual(self.request({'op':'complete','id':job['id'],'result':result},uid=0)[0],out)
        with self.assertRaisesRegex(ValueError,'inactive'):self.seal(job)

    def test_same_uid_is_not_enough_without_the_exact_cgroup(self):
        self.prepare();job=self.claim()
        with patch('scripts.dw_authority.cgroup',return_value='/other-scope'):
            with self.assertRaisesRegex(ValueError,'scope mismatch'):self.seal(job)

    def test_private_key_bytes_are_not_worker_input(self):
        raw=b'-----BEGIN PRIVATE KEY-----\nFAKE_TEST_ONLY\n-----END PRIVATE KEY-----'
        fd=sealed(raw)
        try:
            with self.assertRaisesRegex(ValueError,'Private keys'):
                self.request({'op':'prepare','id':'bad-key','slot':'a','task':'sha256','input_sha256':digest(raw),
                              'program_sha256':digest(b''),'ttl':30,'classification':'DW_ONLY'},fds=[fd])
        finally:os.close(fd)

    def test_runtime_revision_drift_refuses_unstarted_grant(self):
        self.prepare();self.auth.config['source_revision']='another-reviewed-runtime'
        with self.assertRaisesRegex(ValueError,'revision changed'):self.claim()

    def test_public_metadata_never_contains_private_stdout_or_token_hash(self):
        job={'id':'example','token_hash':'hidden','result':{'stdout':base64.b64encode(b'PRIVATE_CANARY').decode(),
            'stderr':base64.b64encode(b'PRIVATE_ERROR').decode(),'returncode':0}}
        public=self.auth.public_job(job)
        self.assertNotIn('token_hash',public);self.assertNotIn('stdout',public['result']);self.assertNotIn('stderr',public['result'])
        self.assertEqual(public['result']['stdout_bytes'],14)

    def test_private_output_refuses_broad_parent_and_overwrite(self):
        from scripts.dw_private import save_private_output
        folder=self.root/'output';folder.mkdir(mode=0o755);folder.chmod(0o755)
        with self.assertRaisesRegex(ValueError,'owner-only'):save_private_output(folder/'value',b'CANARY')
        folder.chmod(0o700);save_private_output(folder/'value',b'CANARY')
        self.assertEqual((folder/'value').stat().st_mode&0o777,0o600)
        with self.assertRaises(FileExistsError):save_private_output(folder/'value',b'changed')

    def test_namespace_filter_has_no_unsupported_abi_fallback(self):
        from scripts.dw_seccomp import namespace_filter
        import struct
        instructions=list(struct.iter_unpack('HBBI',namespace_filter()))
        self.assertIn((6,0,0,0x80000000),instructions)
        with patch('scripts.dw_seccomp.platform.machine',return_value='aarch64'):
            with self.assertRaisesRegex(ValueError,'x86-64'):namespace_filter()


if __name__=='__main__':unittest.main()
