"""Bind a native reply to the exact admitted request, including recovery."""
import hashlib
import json
from pathlib import Path


def require(ok,message):
    if not ok:raise ValueError(message)


def bind(node,request,input_sha256,adapter):
    encoded=json.dumps(request,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
    fields={k:request[k] for k in ('key','task','policy_sha256','runner_sha256')}
    fields.update(host_uid=node['uid'],python_sha256=node['python_sha256'],input_sha256=input_sha256,
                  request_sha256=hashlib.sha256(encoded).hexdigest())
    if adapter=='cluster-job':
        fields.update({k:request[k] for k in ('archive_sha256','revision','memory_bytes','timeout_seconds')})
        if 'disk_bytes' in request:fields['disk_bytes']=request['disk_bytes']
        if 'rollout_scope_sha256' in request:fields['rollout_scope_sha256']=request['rollout_scope_sha256']
        limit=8*1024**2
    else:
        fields['memory_limit_bytes']=request['memory_bytes'];limit=request['output_limit']
    return {'schema':'omc-native-request-binding/1','adapter':adapter,'expected':fields,'output_limit':limit}


def persist(directory,binding):
    directory=Path(directory)
    identity=hashlib.sha256(json.dumps(binding,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    path=directory/('native-request-'+identity+'.json')
    require(not path.is_symlink(),'Native request binding path changed')
    if path.exists():require(json.loads(path.read_text())==binding,'Native request binding changed')
    else:
        with path.open('x') as stream:
            path.chmod(0o600);json.dump(binding,stream,sort_keys=True);stream.flush()
            __import__('os').fsync(stream.fileno())


def from_record(value,adapter,directory=None):
    binding=value.get('native_request_binding')
    if binding is None and directory is not None:
        # A coordinator loaded before this protocol was introduced may still
        # dispatch through an upgraded adapter. Its pre-transport binding is
        # immutable on disk even if the older run.json has no embedded copy.
        selected=next((r for r in value.get('plan',{}).get('candidates',[]) if r.get('node')==value.get('node')), {})
        identity=selected.get('observation',{}).get('owner_identity',{})
        matches=[]
        for path in Path(directory).glob('native-request-*.json'):
            require(not path.is_symlink() and path.stat().st_size<=8192,'Native binding file changed')
            candidate=json.loads(path.read_text());expected=candidate.get('expected',{})
            if (candidate.get('adapter')==adapter and expected.get('key')==value['run_id'] and
                    expected.get('input_sha256')==value['request']['input_sha256'] and identity and
                    all(expected.get(k)==v for k,v in identity.items())):matches.append(candidate)
        require(len(matches)<=1,'Ambiguous original native request binding')
        if matches:binding=matches[0]
    if binding is None:
        # Legacy completed results may be compared with their previously saved
        # native receipt. An ambiguous start without an outbound binding cannot
        # manufacture intent from the newly received response.
        saved=value.get('owner_receipt') or {}
        keys=['key','task','host_uid','policy_sha256','runner_sha256','python_sha256','input_sha256','request_sha256']
        keys+=['archive_sha256','revision','memory_bytes','timeout_seconds'] if adapter=='cluster-job' else ['memory_limit_bytes']
        if adapter=='cluster-job' and 'disk_bytes' in saved:keys.append('disk_bytes')
        require(all(k in saved for k in keys),'Original native request binding unavailable; inspect legacy request')
        binding={'schema':'omc-native-request-binding/1','adapter':adapter,
                 'expected':{k:saved[k] for k in keys},'output_limit':8*1024**2,'legacy_receipt':True}
    require(binding.get('schema')=='omc-native-request-binding/1' and binding.get('adapter')==adapter,'Native request binding mismatch')
    require(binding['expected']['key']==value['run_id'] and
            binding['expected']['input_sha256']==value['request']['input_sha256'],'Original native job/input mismatch')
    return binding


def verify(raw,binding):
    for key,expected in binding['expected'].items():
        require(raw.get(key)==expected,'Native request/result mismatch: '+key)
    limit=binding['output_limit'];require(type(limit) is int and 0<limit<=8*1024**2,'Native output limit')
    return limit
