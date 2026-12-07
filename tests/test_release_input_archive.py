import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from deploy import journal_archive_owner as owner


class ReleaseInputTests(unittest.TestCase):
    def setUp(self):
        self.dir=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.commit='c'*40
        self.sha=lambda b:hashlib.sha256(b).hexdigest()
        self.content=b'installed code'
        self.manifest=json.dumps({'release':self.commit,'files':{'bin/app':self.sha(self.content)}}).encode()
        self.bundle=self.dir/'bundle.tar.gz'
        self.row={'kind':'hoh-release-input','name':'hoh-'+self.commit+'-'+'a'*64+'.tar.gz',
                  'manifest_sha256':self.sha(self.manifest)}

    def pack(self,members):
        with tarfile.open(self.bundle,'w:gz') as archive:
            for name,data in members:
                hdr=tarfile.TarInfo(name);hdr.size=len(data)
                archive.addfile(hdr,io.BytesIO(data))

    def test_restores_every_member_against_native_manifest(self):
        self.pack([('bin/app',self.content),('bundle.json',self.manifest)])
        owner.verify_bundle(self.bundle,self.row)
        for members in ([('bin/app',b'corrupt'),('bundle.json',self.manifest)],
                        [('bundle.json',self.manifest)],
                        [('bin/app',self.content),('bin/app',self.content),('bundle.json',self.manifest)],
                        [('../other',self.content),('bundle.json',self.manifest)]):
            self.pack(members)
            with self.assertRaises(ValueError):owner.verify_bundle(self.bundle,self.row)

    def test_archive_names_cannot_cross_resource_classes_or_roots(self):
        self.assertTrue(owner.is_bundle({'file':self.row,'release_inputs':True}))
        self.assertFalse(owner.is_bundle({'file':{'name':'system.journal'}}))
        for row,enabled in [(self.row,False),({**self.row,'name':'../'+self.row['name']},True)]:
            with self.assertRaises(ValueError):owner.is_bundle({'file':row,'release_inputs':enabled})

    def test_exclusive_retirement_preserves_open_replaced_and_rollback_inputs(self):
        release=self.dir/self.commit;release.mkdir()
        self.pack([('bin/app',self.content),('bundle.json',self.manifest)])
        path=release/'bundle.tar.gz';self.bundle.rename(path);path.chmod(0o600)
        digest=self.sha(path.read_bytes()); st=path.stat()
        self.row.update(name=f'hoh-{self.commit}-{digest}.tar.gz',id=owner.identity(st),allocated=st.st_blocks*512)
        receipt={'status':'DONE_ROLLBACK_RETAINED','commit':self.commit,'archiveSha256':digest,
                 'manifestSha256':self.row['manifest_sha256']}
        meta=release/'receipt.json';meta.write_text(json.dumps(receipt));os.utime(meta,(100,100))
        (self.dir/'release.lock').touch()
        q={'age':7*86400,'release_inputs':True,'file':self.row,'sha256':digest}
        with patch.object(owner,'RELEASES',self.dir),patch.object(owner,'check_guest'),patch.object(owner,'direct_root'),\
             patch.object(owner,'release_json',side_effect=lambda p:json.loads(p.read_bytes())),\
             patch.object(owner,'installed_manifest_matches',return_value=True) as installed,\
             patch.object(owner,'archived',return_value=True),patch.object(owner,'protected_releases',return_value={self.commit}) as protect:
            self.assertEqual(owner.source(q,'verify')['status'],'BUNDLE_INELIGIBLE')
            protect.return_value=set()
            installed.return_value=False
            self.assertEqual(owner.source(q,'retire')['status'],'BUNDLE_INELIGIBLE')
            installed.return_value=True
            self.assertEqual(owner.source(q,'verify')['status'],'VERIFIED')
            with path.open('rb'):
                self.assertEqual(owner.source(q,'retire')['status'],'BUNDLE_IN_USE')
            self.assertTrue(path.is_file())
            self.assertEqual(owner.source(q,'retire')['status'],'RETIRED')
            self.assertEqual(owner.source(q,'stat')['status'],'ABSENT')
            path.write_bytes(b'new upload')
            self.assertEqual(owner.source(q,'stat')['status'],'CHANGED')
            self.assertEqual(meta.read_text(),json.dumps(receipt))
