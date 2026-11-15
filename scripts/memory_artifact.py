"""Registered archive inventory consuming automatically selected RAM/NAS bytes.

The native runner owns memory/storage admission. This consumer never extracts
or executes archive members, and preserves the original source identity when
its representation moves to disk-backed blocks.
"""
import bisect
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import resource
import stat
import tarfile
import time

from . import memory_tier as tier

MAX_MEMBERS = 100000
MAX_EXPANDED = 3 * 1024**3
POLICY = 'omc-artifact-tier-policy/1'


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False,allow_nan=False).encode()


def choose(size, ram_bytes):
    tier.require(type(size) is int and 0 < size <= tier.MAX_INPUT, 'Artifact size bound')
    tier.require(type(ram_bytes) is int and 1024**2 <= ram_bytes <= 32*1024**2, 'Artifact RAM budget bound')
    return {'schema':POLICY, 'mode':'RAM' if size <= ram_bytes else 'NAS_BLOCKS',
            'object_bytes':size, 'ram_cache_bytes':ram_bytes,
            'reason':'OBJECT_FITS_BOUNDED_RAM' if size <= ram_bytes else 'OBJECT_EXCEEDS_BOUNDED_RAM'}


class BlockReader(io.RawIOBase):
    """Seek/read the verified representation, without returning to the source."""
    def __init__(self, blocks, state):
        self.blocks, self.chunks = blocks, state['chunks']
        self.offsets = [0]
        for key,size in self.chunks:
            tier.require(re.fullmatch('[a-f0-9]{64}',key) and type(size) is int and 0<size<=blocks.block_bytes,
                         'Invalid represented block')
            self.offsets.append(self.offsets[-1]+size)
        tier.require(self.offsets[-1]==state['source_bytes'], 'Incomplete representation')
        self.position = 0
        self.delivered = 0

    def readable(self):return True
    def seekable(self):return True
    def tell(self):return self.position
    def seek(self, offset, whence=os.SEEK_SET):
        tier.require(type(offset) is int and whence in (0,1,2), 'Invalid seek')
        position=offset+(0 if whence==0 else self.position if whence==1 else self.offsets[-1])
        tier.require(0<=position<=self.offsets[-1], 'Seek outside represented artifact')
        self.position=position
        return position

    def readinto(self, target):
        self.blocks.check()
        remaining=min(len(target),self.offsets[-1]-self.position)
        delivered=0
        while remaining:
            index=bisect.bisect_right(self.offsets,self.position)-1
            key,size=self.chunks[index]
            data=self.blocks.get(key)
            tier.require(len(data)==size, 'Represented block size changed')
            offset=self.position-self.offsets[index]
            count=min(remaining,size-offset)
            target[delivered:delivered+count]=data[offset:offset+count]
            self.position+=count;delivered+=count;remaining-=count
        self.delivered+=delivered
        return delivered


def inventory(stream, format_name, selected=None):
    """Hash member inventory/payloads in a bounded streaming tar consumer."""
    selected=selected or {}
    if format_name=='makeself-gzip-tar':
        header=stream.read(65536)
        match=re.search(rb'^skip="(\d+)"$',header,re.M)
        tier.require(match and 1<=int(match[1])<=4096, 'Bounded makeself header required')
        stream.seek(0)
        for _ in range(int(match[1])):
            line=stream.readline(65536)
            tier.require(line.endswith(b'\n'), 'Incomplete makeself header line')
        tier.require(stream.peek(2)[:2]==b'\x1f\x8b', 'Makeself payload must be gzip')
    else:
        tier.require(format_name=='gzip-tar', 'Unsupported archive format')
        tier.require(stream.peek(2)[:2]==b'\x1f\x8b', 'Archive must be gzip')
    tree=hashlib.sha256();members=regular=expanded=0;found={}
    # stream=True prevents TarInfo objects accumulating for every member.
    with tarfile.open(fileobj=stream,mode='r|gz',bufsize=65536,stream=True) as archive:
        for member in archive:
            members+=1;expanded+=member.size
            tier.require(members<=MAX_MEMBERS and expanded<=MAX_EXPANDED and
                         0<=member.size<=MAX_EXPANDED and len(member.name)<=4096 and len(member.linkname)<=4096,
                         'Archive inventory bound exceeded')
            row={'path':member.name,'type':member.type.decode('ascii'),'size':member.size,'link':member.linkname}
            if member.isfile():
                regular+=1;sha=hashlib.sha256();count=0
                with archive.extractfile(member) as content:
                    while block:=content.read(1024**2):
                        count+=len(block);tier.require(count<=member.size,'Member exceeds declared size');sha.update(block)
                tier.require(count==member.size,'Incomplete member payload')
                row['sha256']=sha.hexdigest()
                name=member.name.removeprefix('./')
                if name in selected:
                    tier.require(name not in found and row['sha256']==selected[name], 'Installed binary differs from archive member')
                    found[name]=row['sha256']
            tree.update(canonical(row)+b'\n')
    tier.require(members>0 and set(found)==set(selected),'Archive is empty or selected members are missing')
    return {'schema':'omc-archive-inventory/1','members':members,'regular_files':regular,
            'expanded_bytes':expanded,'inventory_sha256':tree.hexdigest(),'selected_members':found,
            'scope':'Archive metadata and file payload integrity; no extraction or member execution'}


def consume(source, expected, store, *, source_uid, source_uri, format_name,
            ram_bytes=4*1024**2, block_bytes=1024**2, storage_identity=None, selected=None):
    source=tier.direct(source);before=source.stat();decision=choose(before.st_size,ram_bytes)
    tier.require(type(block_bytes) is int and 65536<=block_bytes<=min(ram_bytes,4*1024**2),'Block/cache budget mismatch')
    decision['block_bytes']=block_bytes
    tier.require(stat.S_ISREG(before.st_mode), 'Regular artifact required')
    started=time.monotonic();staged=None;fd=None;blocks=None;state=None;state_path=None
    try:
        if decision['mode']=='RAM':
            raw=tier.read_regular(source,ram_bytes)
            tier.require(hashlib.sha256(raw).hexdigest()==expected,'Artifact digest mismatch')
            reader=io.BufferedReader(io.BytesIO(raw),buffer_size=65536)
        else:
            staged=tier.audit(source,expected,store,source_uid=source_uid,cache_bytes=ram_bytes,block_bytes=block_bytes,
                              release=False,storage_identity=storage_identity)
            fd=os.open(Path(store)/'.lock',os.O_RDWR|os.O_NOFOLLOW)
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            state_path=Path(store)/'manifest.json';state=json.loads(tier.read_regular(state_path,tier.MAX_JSON))
            blocks=tier.DiskBlocks(store,ram_bytes,block_bytes,storage_identity)
            tier.require(state['schema']=='omc-memory-tier-artifact/2' and state['status']=='VERIFIED' and
                         state['binding']['source_uid']==source_uid and state['binding']['source_sha256']==expected and
                         state['binding']['source']==str(source) and state['binding']['source_identity']==tier.identity(before) and
                         state['binding']['directory_identity']==blocks.directory_identity,
                         'Consumer representation/source binding differs')
            reader=io.BufferedReader(BlockReader(blocks,state),buffer_size=65536)
        with reader:
            result=inventory(reader,format_name,selected)
        tier.require(tier.identity(source.stat())==tier.identity(before),'Original changed during consumption')
        restored=blocks.read if blocks else 0
        if blocks:
            tier.release_verified(blocks,state,state_path)
            staged=state['result']
        return {'schema':'omc-artifact-consumption/1','status':'VERIFIED','source_uid':source_uid,
                'source_uri':source_uri,'source_sha256':expected,'source_bytes':before.st_size,
                'role':'TOOL_RELEASE_ARTIFACT','decision':decision,'inventory':result,
                'consumer_disk_read_bytes':restored,'staging':staged,
                'policy_revision':POLICY,'elapsed_seconds':time.monotonic()-started,
                'process_peak_rss_bytes':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*1024}
    finally:
        if fd is not None:os.close(fd)


def consume_installed(install,tool,index=0,*,ram_bytes=4*1024**2,block_bytes=1024**2,store=None,expected_ram_bytes=None):
    namespace,artifacts,lease=tier.managed_store(store)
    item=install['tools'][tool];rows=item.get('artifacts',[])
    tier.require(type(index) is int and 0<=index<len(rows),'Registered artifact index required')
    row=rows[index]
    tier.require(row.get('verification')=='UPSTREAM_SHA256','Upstream-verified artifact required')
    if tool=='netdata':
        format_name='makeself-gzip-tar'
        selected={'bin/srv/netdata':item['binary_sha256']['netdata'],
                  'bin/netdatacli':item['binary_sha256']['netdatacli']}
    elif Path(row['path']).name.endswith('.tar.gz'):
        format_name='gzip-tar';selected={}
    else:raise ValueError('UNSUPPORTED: no registered archive consumer for this artifact format')
    tier.require(Path(row['path']).stat().st_size+tier.MAX_JSON<=lease['budget_bytes'],
                 'Artifact exceeds native growth reservation')
    result=consume(row['path'],row['sha256'],namespace,
                   source_uid=f'omc:tool-artifact:{tool}:{row["sha256"]}',source_uri=row['url'],
                   format_name=format_name,ram_bytes=ram_bytes,block_bytes=block_bytes,selected=selected,
                   storage_identity=tier.managed_storage_identity(artifacts,lease))
    result['managed_lease_id']=lease['id']
    own=Path('/proc/self/cgroup').read_text().strip().removeprefix('0::')
    group=Path('/sys/fs/cgroup')/own.lstrip('/')
    kernel={name:(group/name).read_text().strip() for name in
            ('memory.max','memory.swap.max','memory.peak','memory.events')}
    tier.require(kernel['memory.max'].isdecimal() and 128*1024**2<=int(kernel['memory.max'])<=8*1024**3 and
                 (expected_ram_bytes is None or kernel['memory.max']==str(expected_ram_bytes)) and kernel['memory.swap.max']=='0',
                 'Actual native memory/swap limits differ')
    events=dict(line.split() for line in kernel['memory.events'].splitlines())
    tier.require(events.get('oom')=='0' and events.get('oom_kill')=='0','Artifact scope reported OOM')
    result['kernel']=kernel
    tier.atomic(artifacts/'memory-artifact-result.json',canonical(result)+b'\n')
    return result
