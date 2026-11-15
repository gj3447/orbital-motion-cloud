#!/usr/bin/env python3
"""Bounded repeated snapshot transport/replay and allowlist-change measurements."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import selectors
import statistics
import subprocess
import tempfile
import time

try:
    from . import p2p_hswm_probe as p
except ImportError:
    import p2p_hswm_probe as p


@contextmanager
def serve(raw, binary, server, client):
    process = subprocess.Popen([str(binary),'serve','--identity',str(server[0]),'--allow-peer',client[1],
                                '--sha256',p.sha(raw),'--size',str(len(raw)),'--timeout','20'],
                               stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    try:
        process.stdin.write(raw);process.stdin.close()
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout,selectors.EVENT_READ)
            p.require(selector.select(5),'No provider readiness')
            message=json.loads(process.stdout.readline())
        yield process,message['address']
    finally:
        if process.poll() is None:process.terminate()
        process.wait(timeout=5);process.stdout.close();process.stderr.close()


def timed(fn):
    start=time.monotonic_ns();result=fn()
    return result,(time.monotonic_ns()-start)/1e6


def run(binary):
    runtime=p.native_pins()
    model_path=p.ROOT/'graph/opensource-validation.json'
    model_raw=model_path.read_bytes();model=json.loads(model_raw)
    files={'sources/'+name:p.read_bytes(p.ROOT/name) for name in p.source_paths(model)}
    with tempfile.TemporaryDirectory(prefix='omc-p2p-measure-') as temporary:
        work=Path(temporary)
        exported,export_ms=timed(lambda:json.loads(p.node('export','--model',model_path,'--output-dir',work/'bundle').stdout))
        files.update({'bundle/'+name:p.read_bytes(work/'bundle'/name) for name in p.BUNDLE})
        raw,pack_ms=timed(lambda:p.pack(files));selection=p.sha(files['bundle/content.json'])
        identities={}
        for name in ('server','client','replacement'):
            key=work/(name+'.key')
            result=subprocess.run([str(binary),'keygen','--identity',str(key)],capture_output=True,check=True,timeout=5)
            identities[name]=key,json.loads(result.stdout)['peer_id']
        samples=[]
        for i in range(11):
            folder=work/str(i);folder.mkdir()
            received,transfer_ms=p.trial(raw,folder,binary,identities)
            _,unpack_ms=timed(lambda:p.unpack(received,folder/'receiver',selection))
            checked,replay_ms=timed(lambda:json.loads(p.node('replay','--output-dir',folder/'receiver/bundle','--source-root',folder/'receiver/sources').stdout))
            p.require(checked['persistedReplay']=='PASS' and checked['questions']==exported['questions'],'Replay changed')
            cached,cache_ms=timed(lambda:p.fetch(binary=binary,identity=identities['client'][0],peer=identities['server'][1],
                address='/ip4/127.0.0.1/tcp/1',sha256=p.sha(raw),size=len(raw),output=folder/'received.zip',timeout=1))
            p.require(cached['status']=='CACHE_VERIFIED' and not cached['peer_authenticated_this_call'],'Cache behavior changed')
            samples.append({'iteration':i,'warmup':i==0,'transferWallMs':transfer_ms,'unpackWallMs':unpack_ms,
                            'nativeReplayWallMs':replay_ms,'offlineCacheWallMs':cache_ms,'questionsMatched':len(checked['questions'])})

        # No listener: failed fresh transfer must not publish a partial file.
        offline=work/'offline.zip';start=time.monotonic_ns()
        try:
            p.fetch(binary=binary,identity=identities['client'][0],peer=identities['server'][1],address='/ip4/127.0.0.1/tcp/1',
                    sha256=p.sha(raw),size=len(raw),output=offline,timeout=1)
            raise AssertionError('Offline transfer accepted')
        except p.Refused as error:
            offline_result={'outcome':'REJECTED','elapsedMs':(time.monotonic_ns()-start)/1e6,'reason':str(error)[:500],'partialPublished':offline.exists()}
        p.require(not offline.exists(),'Partial offline publication')
        recovered,_=p.trial(raw,work,binary,identities)
        p.require(p.sha(recovered)==p.sha(raw),'Full retry failed')

        # Restart boundary changes the allowlist; no claim of live ACL mutation.
        with serve(raw,binary,identities['server'],identities['replacement']) as (server,address):
            kwargs=dict(binary=binary,peer=identities['server'][1],address=address,sha256=p.sha(raw),size=len(raw),timeout=2)
            start=time.monotonic_ns()
            try:
                p.fetch(identity=identities['client'][0],output=work/'denied.zip',**kwargs)
                raise AssertionError('Removed client accepted')
            except p.Refused as error:
                denied={'outcome':'REJECTED','elapsedMs':(time.monotonic_ns()-start)/1e6,'reason':str(error)[:500]}
            allowed=p.fetch(identity=identities['replacement'][0],output=work/'replacement.zip',**kwargs)
            p.require(server.wait(timeout=5)==0,'Replacement transfer did not finish')
            cache=p.fetch(identity=identities['client'][0],output=work/'received.zip',**kwargs)
        p.require(p.native_pins()==runtime and model_path.read_bytes()==model_raw,'Runtime/input changed')
        summary={}
        for key in ('transferWallMs','unpackWallMs','nativeReplayWallMs','offlineCacheWallMs'):
            values=[s[key] for s in samples if not s['warmup']]
            summary[key]={'n':len(values),'median':statistics.median(values),'min':min(values),'max':max(values)}
        return {'schema':'omc-p2p-hswm-benchmark/1','observedAt':datetime.now(timezone.utc).isoformat(),
            'sourceModel':str(model_path.relative_to(p.ROOT)),'sourceModelSha256':p.sha(model_raw),'runnerSha256':p.sha(Path(__file__).read_bytes()),
            'nativeRuntime':runtime,'transportBinarySha256':p.sha(binary.read_bytes()),'archiveBytes':len(raw),'exportWallMs':export_ms,'packWallMs':pack_ms,
            'samples':samples,'summary':summary,'offlineFreshTransfer':offline_result,'fullRetry':'PASS',
            'allowlistRestart':{'removedClient':denied,'replacementClient':allowed['status'],'oldLocalCache':cache['status'],
                               'cachePeerAuthenticated':cache['peer_authenticated_this_call'],'liveRevocation':'NOT_IMPLEMENTED'},
            'scope':'LOOPBACK_PROCESS_START_TRANSFER_AND_NATIVE_REPLAY; NOT_LINK_BANDWIDTH',
            'limitations':['10 serial measured repeats and one excluded warmup, no population confidence claim.','No partial-byte resume or automatic retry.','Cache integrity does not authorize continued use after permission revocation.','WAN/NAT and cross-host libp2p are not measured.']}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary',type=Path,default=p.ROOT/'.local/bin/omc-p2p')
    parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    value=run(args.binary.resolve());p.publish(args.out,p.encoded(value)+b'\n')
    print(json.dumps({'status':'PASS','summary':value['summary'],'allowlistRestart':value['allowlistRestart']},ensure_ascii=False))

if __name__=='__main__':main()
