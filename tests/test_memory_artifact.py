import errno
import hashlib
import io
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from scripts import memory_artifact as artifact
from scripts import memory_tier as tier


class ArtifactTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.source=self.root/'fixture.tar.gz'
        self.payload=os.urandom(2*1024**2)
        with tarfile.open(self.source,'w:gz') as archive:
            member=tarfile.TarInfo('payload.bin');member.size=len(self.payload)
            archive.addfile(member,io.BytesIO(self.payload))
        self.sha=hashlib.sha256(self.source.read_bytes()).hexdigest()
        self.selected={'payload.bin':hashlib.sha256(self.payload).hexdigest()}

    def consume(self,store,ram):
        return artifact.consume(self.source,self.sha,store,source_uid='artifact:test:'+self.sha,
                                source_uri='https://example.invalid/pinned-release',format_name='gzip-tar',
                                ram_bytes=ram,selected=self.selected)

    def test_same_consumer_uses_ram_or_disk_without_changing_source_identity(self):
        memory=self.consume(self.root/'unused',4*1024**2)
        disk=self.consume(self.root/'blocks',1024**2)
        self.assertEqual(memory['decision']['mode'],'RAM')
        self.assertEqual(disk['decision']['mode'],'NAS_BLOCKS')
        self.assertFalse((self.root/'unused').exists())
        self.assertEqual(memory['inventory'],disk['inventory'])
        for k in ('source_uid','source_uri','source_sha256','role'):
            self.assertEqual(memory[k],disk[k])
        self.assertGreater(disk['consumer_disk_read_bytes'],0)
        self.assertEqual(disk['staging']['released_payload_bytes'],self.source.stat().st_size)
        self.assertFalse(list((self.root/'blocks').glob('*.block')))
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).hexdigest(),self.sha)

    def test_consumer_detects_corrupt_representation_instead_of_falling_back_to_source(self):
        original=artifact.inventory
        def corrupt(reader,*args):
            block=next((self.root/'blocks').glob('*.block'))
            raw=block.read_bytes();block.write_bytes(bytes([raw[0]^1])+raw[1:])
            return original(reader,*args)
        with patch.object(artifact,'inventory',side_effect=corrupt):
            with self.assertRaisesRegex(ValueError,'digest mismatch'):
                self.consume(self.root/'blocks',1024**2)
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).hexdigest(),self.sha)

    def test_disk_full_is_explicit_and_does_not_substitute_other_storage(self):
        write=tier.atomic
        def full(path,raw):
            if path.suffix=='.block':raise OSError(errno.ENOSPC,'fixture disk full')
            return write(path,raw)
        with patch.object(tier,'atomic',side_effect=full):
            with self.assertRaises(OSError):self.consume(self.root/'blocks',1024**2)
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).hexdigest(),self.sha)
        self.assertEqual(set(p.name for p in self.root.iterdir()),{'fixture.tar.gz','blocks'})

    def test_makeself_header_is_parsed_as_data_and_binary_member_is_checked(self):
        raw=self.source.read_bytes();self.source.write_bytes(b'#!/bin/sh\nskip="2"\n'+raw)
        self.sha=hashlib.sha256(self.source.read_bytes()).hexdigest()
        result=artifact.consume(self.source,self.sha,self.root/'blocks',source_uid='fixture',source_uri='urn:fixture',
                                format_name='makeself-gzip-tar',ram_bytes=1024**2,selected=self.selected)
        self.assertEqual(result['inventory']['selected_members'],self.selected)
        with self.assertRaisesRegex(ValueError,'differs'):
            artifact.consume(self.source,self.sha,self.root/'again',source_uid='fixture',source_uri='urn:fixture',
                             format_name='makeself-gzip-tar',ram_bytes=4*1024**2,selected={'payload.bin':'0'*64})

    def test_source_and_expansion_bounds_are_enforced(self):
        with self.assertRaises(ValueError):artifact.choose(tier.MAX_INPUT+1,1024**2)
        with patch.object(artifact,'MAX_EXPANDED',1024):
            with self.assertRaisesRegex(ValueError,'inventory bound'):
                self.consume(self.root/'unused',4*1024**2)

if __name__=='__main__':unittest.main()
