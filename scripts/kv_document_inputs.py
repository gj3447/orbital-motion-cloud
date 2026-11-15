"""Prepare approved, pinned public paper excerpts for the native KV consumer.

Only the excerpt data crosses to MH. PDFs, extraction code and signing keys stay
DW. The original PDF hash and deterministic extraction recipe remain local.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
OWNER=ROOT.parent/'METAHUMOTONIC_DASHBOARD'
sys.path.insert(0,str(OWNER/'scripts'))
import resource_kv_documents as review

PAPERS=(
    ('tmo-asplos2022.pdf','676e895593b08654f705c0e70c580ff797d9e9420a152294dd5e0c60a39e7c60',
     'https://www.cs.cmu.edu/~dskarlat/publications/tmo_asplos22.pdf','ABSTRACT'),
    ('lmcache-2510.09665v2.pdf','a1b6a90258c7e9091f24603ca4cff85f9f47410be10f5de89b7f902a2d3f6417',
     'https://arxiv.org/pdf/2510.09665v2','KV cache has traditionally'),
    ('mooncake-fast2025.pdf','543e56c541523c5e807d2231370f96749b2294bc901266397a7265b18ae2c130',
     'https://www.usenix.org/system/files/fast25-qin.pdf','Abstract'),
    ('flexgen-icml2023.pdf','7cd9673c37640011d38ef4b8595f5e1e09a85b1f803a3734f19c97ca66c75b9e',
     'https://proceedings.mlr.press/v202/sheng23a/sheng23a.pdf','Abstract'),
)


def excerpts():
    docs=[];origins=[]
    for filename,expected,uri,marker in PAPERS:
        path=ROOT/'.local/rebalance-research/papers'/filename
        info=path.stat();review.require(not path.is_symlink() and 0<info.st_size<=8<<20,'Bounded pinned paper required')
        raw=path.read_bytes();review.require(hashlib.sha256(raw).hexdigest()==expected,'Original paper digest differs')
        extracted=subprocess.run(['pdftotext','-f','1','-l','3',str(path),'-'],capture_output=True,check=True,timeout=10).stdout
        review.require(len(extracted)<=131072,'Extracted paper bound')
        text=' '.join(extracted.decode('utf-8').split());start=text.find(marker)
        review.require(start>=0,'Registered excerpt marker missing')
        # Cut at the last complete word within 5,500 UTF-8 bytes. No filler or
        # repeated text is introduced to manufacture a large context.
        excerpt=text[start:].encode()[:5500].decode('utf-8',errors='ignore').rsplit(' ',1)[0]
        sha=hashlib.sha256(excerpt.encode()).hexdigest();uid='omc:paper-excerpt:'+sha
        docs.append({'uid':uid,'source_uri':uri,'text':excerpt,'sha256':sha})
        origins.append({'uid':uid,'pdf_file':filename,'pdf_sha256':expected,
                        'extracted_text_sha256':hashlib.sha256(extracted).hexdigest(),
                        'recipe':{'tool':'pdftotext','first_page':1,'last_page':3,'whitespace':'split/join',
                                  'start_marker':marker,'max_utf8_bytes':5500,'end':'last_complete_word'}})
    review.documents(docs)
    return {'schema':'omc-kv-public-excerpts/1','documents':docs,'origins':origins,
            'scope':'Pinned public paper excerpts; no new research claim or source execution'}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--operation-id',required=True);p.add_argument('--mode',choices=('baseline','disk'),required=True)
    p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    corpus=excerpts();value=review.source({'schema':review.INPUT_SCHEMA,'mode':a.mode,
                                        'operation_id':a.operation_id,'documents':corpus['documents']})
    a.output.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    fd=os.open(a.output,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'wb') as f:f.write(review.encoded(value));f.flush();os.fsync(f.fileno())
    provenance=a.output.with_suffix(a.output.suffix+'.origins.json')
    fd=os.open(provenance,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'wb') as f:f.write(review.encoded(corpus['origins']));f.flush();os.fsync(f.fileno())
    print(json.dumps({'output':str(a.output),'sha256':hashlib.sha256(a.output.read_bytes()).hexdigest(),
                      'documents':len(value['documents']),'bytes':a.output.stat().st_size,'model_started':False}))


if __name__=='__main__':main()
