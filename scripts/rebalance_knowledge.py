"""Bounded read-only OMC AI-native knowledge graph reader."""
import argparse, hashlib, json, re
from collections import Counter
from pathlib import Path
try:
    from .placement import Refused
except ImportError:
    from placement import Refused
ROOT = Path(__file__).resolve().parents[1]
GRAPH_SCHEMA = 'omc-rebalance-knowledge/1'
CONTRACT_SCHEMA = 'omc-rebalance-knowledge-contract/1'
CONTEXT_SCHEMA = 'omc-rebalance-knowledge-context/1'
QUERY_SCHEMA = 'omc-rebalance-knowledge-query/1'
MAX_CONTEXT_BYTES, MAX_GRAPH_BYTES, MAX_CONTRACT_BYTES = (1024, 512 * 1024, 128 * 1024)
MAX_OWNER_RECORD_BYTES = 512 * 1024
MAX_OWNER_LEDGER_SCAN_BYTES = 16 * 1024 * 1024
UID = re.compile('^[A-Za-z0-9][A-Za-z0-9:._-]{0,191}$')

def _json(path, limit):
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
            raise Refused('Knowledge JSON is not a bounded regular file')
        data = path.read_bytes()
        if len(data) > limit:
            raise Refused('Knowledge JSON exceeds bound')
        value = json.loads(data.decode('utf-8'))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise Refused('Invalid knowledge JSON: ' + str(error)) from error
    if not isinstance(value, dict):
        raise Refused('Knowledge JSON must be an object')
    return value

def _uid(x):
    return isinstance(x, str) and bool(UID.fullmatch(x))

def _uids(x):
    return isinstance(x, list) and all((_uid(v) for v in x)) and (len(x) == len(set(x)))

def _strings(x):
    return isinstance(x, list) and all((isinstance(v, str) and v for v in x)) and (len(x) == len(set(x)))

def _relative(x):
    return isinstance(x, str) and bool(x) and (len(x) <= 512) and (not Path(x).is_absolute()) and ('..' not in Path(x).parts)

def _descendant(base, relative, label):
    """Reject absolute/traversal paths and each lexical symlink before resolve."""
    if not _relative(relative):
        raise Refused('Invalid ' + label + ' path')
    if base.is_symlink() or not base.is_dir():
        raise Refused(label.capitalize() + ' path escapes approved root')
    current = base
    for part in Path(relative).parts:
        current /= part
        if current.is_symlink():
            raise Refused(label.capitalize() + ' path contains symlink')
    if not current.is_file() or not current.resolve().is_relative_to(base.resolve()):
        raise Refused('Invalid ' + label + ' path')
    return current.resolve()

def _source(node, contract, root):
    if node.get('owner') != 'THE_GREAT_FLOW' or contract.get('source_roots') != {'THE_GREAT_FLOW': '../THE_GREAT_FLOW'}:
        raise Refused('Unknown source owner')
    if root.is_symlink() or not root.is_dir():
        raise Refused('Source path escapes approved owner root')
    return _descendant(root.parent / 'THE_GREAT_FLOW', node.get('path'), 'source')


def _scan_owner_runs(path, work_id):
    """Read only matching publications from a growing, bounded owner ledger.

    Keep a per-record bound and a total I/O bound; unrelated completed research
    must not invalidate an unchanged publication merely by growing the ledger.
    """
    if path.is_symlink() or not path.is_file() or path.stat().st_size>MAX_OWNER_LEDGER_SCAN_BYTES:
        raise Refused('Owner ledger missing, linked, or exceeds bounded scan')
    decoder=json.JSONDecoder();buffer='';eof=False;scanned=0
    with path.open(encoding='utf-8') as stream:
        def fill():
            nonlocal buffer,eof,scanned
            chunk=stream.read(16384);scanned+=len(chunk.encode('utf-8'))
            if scanned>MAX_OWNER_LEDGER_SCAN_BYTES:raise Refused('Owner ledger scan exceeds bound')
            buffer+=chunk;eof=not chunk
        def peek():
            nonlocal buffer
            buffer=buffer.lstrip(' \t\r\n')
            while not buffer and not eof:fill();buffer=buffer.lstrip(' \t\r\n')
            return buffer[:1]
        def expect(token):
            nonlocal buffer
            if peek()!=token:raise Refused('Invalid owner ledger structure')
            buffer=buffer[1:]
        def value():
            nonlocal buffer
            peek()
            while True:
                try:result,end=decoder.raw_decode(buffer)
                except json.JSONDecodeError:
                    if eof or len(buffer.encode('utf-8'))>MAX_OWNER_RECORD_BYTES:
                        raise Refused('Invalid or oversized owner ledger record')
                    fill();continue
                if not eof and (end==len(buffer) or buffer[end] not in ' \t\r\n,]}:'):
                    fill();continue
                if len(buffer[:end].encode('utf-8'))>MAX_OWNER_RECORD_BYTES:
                    raise Refused('Owner ledger record exceeds bound')
                buffer=buffer[end:];return result
        expect('{');keys=set();schema=None;matches=[];count=0
        while peek()!='}':
            key=value()
            if not isinstance(key,str) or key in keys or len(keys)>=64:
                raise Refused('Invalid or duplicate owner ledger field')
            keys.add(key);expect(':')
            if key=='runs':
                expect('[')
                while peek()!=']':
                    record=value();count+=1
                    if count>4096:raise Refused('Owner ledger run count exceeds bound')
                    if isinstance(record,dict) and record.get('id')==work_id:matches.append(record)
                    if peek()==']':break
                    expect(',')
                    if peek()==']':raise Refused('Trailing owner ledger comma')
                expect(']')
            else:
                item=value()
                if key=='schema':schema=item
            if peek()=='}':break
            expect(',')
            if peek()=='}':raise Refused('Trailing owner ledger comma')
        expect('}')
        if peek() or schema!='research-workflow/1' or 'runs' not in keys:
            raise Refused('Invalid owner publication ledger')
    return matches

def _owner_runs(path, work_id):
    try:return _scan_owner_runs(path,work_id)
    except (OSError,UnicodeError) as error:
        raise Refused('Cannot read owner publication ledger') from error

def _owner_publication(node, contract, root):
    """Verify a bounded owner ledger without promoting its AI content authority."""
    required = {'owner_ledger', 'owner_work_id', 'owner_artifact_kind', 'owner_commit'}
    if not required <= set(node):
        raise Refused('Missing owner publication fields')
    if node['owner_ledger'] != 'graph/research-workflow.json':
        raise Refused('Unknown owner publication ledger')
    ledger_path = _descendant(root.parent / 'THE_GREAT_FLOW', node['owner_ledger'], 'owner ledger')
    work_id, kind, commit = node['owner_work_id'], node['owner_artifact_kind'], node['owner_commit']
    if not isinstance(work_id, str) or not re.fullmatch('[a-z0-9][a-z0-9-]{0,62}', work_id):
        raise Refused('Invalid owner publication work id')
    if kind not in {'WHAT_IS', 'HOW_TO'} or not isinstance(commit, str) or not re.fullmatch('[0-9a-f]{40,64}', commit):
        raise Refused('Invalid owner publication artifact pin')
    runs = _owner_runs(ledger_path,work_id)
    if len(runs) != 1 or runs[0].get('state') != 'COMPLETE' or not isinstance(runs[0].get('artifacts'), list):
        raise Refused('Owner workflow is not COMPLETE')
    artifacts = [artifact for artifact in runs[0]['artifacts'] if isinstance(artifact, dict) and artifact.get('kind') == kind]
    if len(artifacts) != 1:
        raise Refused('Owner publication artifact missing')
    artifact = artifacts[0]
    if artifact.get('authority') != 'SECONDARY_AI' or artifact.get('source_path') != node.get('path') or \
            artifact.get('source_sha256') != node.get('sha256') or artifact.get('commit') != commit:
        raise Refused('Owner publication pin mismatch')

def _contract_errors(c):
    if not isinstance(c, dict) or c.get('schema') != CONTRACT_SCHEMA:
        return ['Invalid graph contract schema']
    e = []
    for k in ('node_types', 'authorities', 'statuses'):
        v = c.get(k)
        if not _strings(v):
            e.append('Invalid contract ' + k)
    if e:
        return e
    types = set(c['node_types'])
    rules = c.get('node_rules')
    if not isinstance(rules, dict) or set(rules) != types:
        e.append('Invalid contract node rules')
    else:
        for typ, rule in rules.items():
            if not isinstance(rule, dict) or not _strings(rule.get('authorities')) or (not _strings(rule.get('statuses'))) or (not set(rule['authorities']) <= set(c['authorities'])) or (not set(rule['statuses']) <= set(c['statuses'])):
                e.append('Invalid contract node rule ' + typ)
    p = c.get('predicates')
    if not isinstance(p, dict) or not p:
        e.append('Invalid contract predicates')
    else:
        for name, s in p.items():
            if not isinstance(name, str) or not isinstance(s, dict):
                e.append('Invalid predicate')
                continue
            if any((not _strings(s.get(k)) for k in ('domain', 'range', 'statuses'))):
                e.append('Invalid predicate ' + name)
                continue
            if not set(s['domain'] + s['range']) <= types or not set(s['statuses']) <= set(c['statuses']):
                e.append('Invalid predicate ' + name)
            if any((not isinstance(s.get(k), int) or s[k] < 0 for k in ('out_min', 'in_min'))) or any((s.get(k) is not None and (not isinstance(s[k], int) or s[k] < 0) for k in ('out_max', 'in_max'))) or (not isinstance(s.get('meaning'), str)) or (not s['meaning']):
                e.append('Invalid predicate ' + name)
    return e

def _answer(nodes, edges, resource):
    features = sorted((e['source'] for e in edges if e['type'] == 'APPLIES_TO' and e['target'] == resource))
    return {'features': features, 'research_sources': sorted({e['source'] for e in edges if e['type'] == 'EVIDENCES' and e['target'] in features}), 'runtime_paths': sorted({e['target'] for e in edges if e['type'] == 'IMPLEMENTED_BY' and e['source'] in features}), 'gaps': sorted({e['target'] for e in edges if e['type'] == 'HAS_GAP' and e['source'] in features})}

def validate(graph, contract, root=ROOT):
    errors = _contract_errors(contract)
    if not isinstance(graph, dict):
        return errors + ['Graph must be an object']
    if graph.get('schema') != GRAPH_SCHEMA:
        errors.append('Wrong graph schema')
    raw_nodes, raw_edges, questions = (graph.get('nodes'), graph.get('edges'), graph.get('competency_questions'))
    if not all((isinstance(x, list) for x in (raw_nodes, raw_edges, questions))):
        return errors + ['Graph nodes, edges, and competency_questions must be arrays']
    if errors:
        return errors
    nodes = {}
    types = set(contract['node_types'])
    rules = contract['node_rules']
    for i, n in enumerate(raw_nodes):
        if not isinstance(n, dict):
            errors.append('Invalid node ' + str(i))
            continue
        u = n.get('uid')
        if not _uid(u) or u in nodes:
            errors.append('Duplicate/invalid node UID ' + str(u))
            continue
        nodes[u] = n
        typ = n.get('type')
        if not isinstance(typ, str) or typ not in types:
            errors.append('Unknown node type ' + u)
            continue
        if not isinstance(n.get('authority'), str) or n.get('authority') not in rules[typ]['authorities']:
            errors.append('Invalid node authority ' + u)
        if not isinstance(n.get('status'), str) or n.get('status') not in rules[typ]['statuses']:
            errors.append('Invalid node status ' + u)
        if not isinstance(n.get('label'), str) or not n['label']:
            errors.append('Invalid node label ' + u)
        refs = n.get('source_refs', [])
        if typ == 'Source':
            if refs not in (None, []):
                errors.append('Source must not have source_refs ' + u)
            if n.get('content_authority') != 'SECONDARY_AI' or n.get('publication_status') not in {'LOCAL_RESEARCH_DRAFT_NOT_OWNER_PUBLISHED', 'OWNER_WORKFLOW_COMPLETE'}:
                errors.append('Invalid source content authority ' + u)
            try:
                if hashlib.sha256(_source(n, contract, root).read_bytes()).hexdigest() != n.get('sha256'):
                    errors.append('Stale source ' + u)
                if n.get('publication_status') == 'OWNER_WORKFLOW_COMPLETE':
                    _owner_publication(n, contract, root)
            except (OSError, Refused) as x:
                errors.append(str(x))
        elif not _uids(refs) or not refs:
            errors.append('Missing provenance ' + u)
        if typ == 'RuntimePath':
            try:
                _descendant(root, n.get('path'), 'runtime')
            except (OSError, Refused) as x:
                errors.append(str(x) + ' ' + u)
    for n in nodes.values():
        if _uids(n.get('source_refs', [])):
            for r in n.get('source_refs', []):
                if nodes.get(r, {}).get('type') != 'Source':
                    errors.append('Missing source reference ' + str(r))
    seen = set()
    triples = set()
    out = Counter()
    inc = Counter()
    edges = []
    for i, e in enumerate(raw_edges):
        if not isinstance(e, dict):
            errors.append('Invalid edge ' + str(i))
            continue
        u, k, s, t = (e.get('uid'), e.get('type'), e.get('source'), e.get('target'))
        if not _uid(u) or u in seen or u in nodes:
            errors.append('Duplicate/invalid edge UID ' + str(u))
            continue
        seen.add(u)
        spec = contract['predicates'].get(k) if isinstance(k, str) else None
        if not isinstance(spec, dict):
            errors.append('Unknown predicate ' + str(k))
            continue
        if not isinstance(s, str) or not isinstance(t, str) or s not in nodes or (t not in nodes):
            errors.append('Missing edge endpoint ' + u)
            continue
        if e.get('authority') != 'SECONDARY_AI':
            errors.append('Invalid edge authority ' + u)
        if e.get('status') not in spec['statuses']:
            errors.append('Invalid edge status ' + u)
        if nodes.get(e.get('source_ref'), {}).get('type') != 'Source':
            errors.append('Invalid edge provenance ' + u)
        if k in {'IMPLEMENTED_BY', 'REALIZES'} and e.get('evidence') != 'SOURCE_PRESENT_NOT_RUNTIME_PROOF':
            errors.append('Missing runtime evidence boundary ' + u)
        triple = (k, s, t)
        if triple in triples:
            errors.append('Duplicate edge ' + repr(triple))
            continue
        triples.add(triple)
        edges.append(e)
        out[s, k] += 1
        inc[t, k] += 1
        if nodes[s].get('type') not in spec['domain'] or nodes[t].get('type') not in spec['range']:
            errors.append('Domain/range violation ' + u)
    for k, spec in contract['predicates'].items():
        for u, n in nodes.items():
            if n.get('type') in spec['domain'] and (out[u, k] < spec['out_min'] or (spec['out_max'] is not None and out[u, k] > spec['out_max'])):
                errors.append('Outgoing cardinality ' + u + ':' + k)
            if n.get('type') in spec['range'] and (inc[u, k] < spec['in_min'] or (spec['in_max'] is not None and inc[u, k] > spec['in_max'])):
                errors.append('Incoming cardinality ' + u + ':' + k)
    ids = set()
    for i, q in enumerate(questions):
        if not isinstance(q, dict) or not _uid(q.get('id')) or q['id'] in ids:
            errors.append('Duplicate/invalid competency question ' + str(i))
            continue
        ids.add(q['id'])
        if 'resource' in q:
            if not isinstance(q['resource'], str) or nodes.get(q['resource'], {}).get('type') != 'Resource':
                errors.append('Invalid competency resource ' + q['id'])
                continue
            a = _answer(nodes, edges, q['resource'])
            for key in ('features', 'research_sources', 'runtime_paths', 'gaps'):
                got = q.get('expected_' + key)
                if not _uids(got) or sorted(got) != a[key]:
                    errors.append('Wrong competency answer ' + q['id'] + ':' + key)
        elif 'roles' in q:
            roles = q.get('roles')
            paths = []
            if not _uids(roles) or any((nodes.get(x, {}).get('type') != 'Role' for x in roles)):
                errors.append('Invalid competency roles ' + q['id'])
                continue
            for role in roles:
                target = [e['target'] for e in edges if e['type'] == 'REALIZES' and e['source'] == role]
                if len(target) == 1:
                    paths += target
            if not _uids(q.get('expected_runtime_paths')) or sorted(q['expected_runtime_paths']) != sorted(paths):
                errors.append('Wrong competency answer ' + q['id'] + ':runtime_paths')
        else:
            errors.append('Invalid competency question ' + q['id'])
    return errors

def load_checked(root=ROOT):
    root = Path(root)
    g = _json(root / 'graph/rebalance-knowledge.json', MAX_GRAPH_BYTES)
    c = _json(root / 'graph/rebalance-knowledge-contract.json', MAX_CONTRACT_BYTES)
    e = validate(g, c, root)
    if e:
        raise Refused('Rebalance knowledge graph invalid: ' + '; '.join(e))
    return g

def _map(g):
    return {n['uid']: n for n in g['nodes']}

def _slice(g, v):
    n = _map(g)
    requested = str(v).lower()
    match = [
        x['uid'] for x in n.values()
        if x['type'] == 'Resource' and (
            x['uid'] == v or x['uid'].rsplit(':', 1)[-1].lower() == requested
            or x['label'].lower() == requested
        )
    ]
    if len(match) != 1:
        raise Refused('Unknown resource ' + str(v))
    a = _answer(n, g['edges'], match[0])
    return {'resource': n[match[0]], **{k: [n[x] for x in vs] for k, vs in a.items()}}

def query(g, resource=None, question=None):
    if bool(resource) == bool(question):
        raise Refused('Specify exactly one of resource or question')
    if resource:
        return {'schema': QUERY_SCHEMA, 'query': {'resource': resource}, 'result': _slice(g, resource)}
    qs = {x['id']: x for x in g['competency_questions']}
    if question not in qs:
        raise Refused('Unknown question ' + str(question))
    q = qs[question]
    if 'resource' in q:
        return {'schema': QUERY_SCHEMA, 'query': {'question': question}, 'result': _slice(g, q['resource'])}
    n = _map(g)
    p = {e['source']: e['target'] for e in g['edges'] if e['type'] == 'REALIZES'}
    return {'schema': QUERY_SCHEMA, 'query': {'question': question}, 'result': {'roles': [{'role': n[x], 'runtime_path': n[p[x]]} for x in q['roles']]}}

def _digest(g):
    return 'sha256:' + hashlib.sha256(json.dumps(g, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()

def validate_context(v):
    if not isinstance(v, dict) or set(v) != {'schema', 'advisory_only', 'graph_digest', 'source_pins', 'hardware_summary'}:
        raise Refused('Invalid knowledge context shape')
    if v['schema'] != CONTEXT_SCHEMA or v['advisory_only'] is not True or (not isinstance(v['graph_digest'], str)) or (not re.fullmatch('sha256:[0-9a-f]{64}', v['graph_digest'])):
        raise Refused('Invalid knowledge context identity')
    pins = v['source_pins']
    if not isinstance(pins, dict) or not pins or any((not _uid(k) or not isinstance(x, str) or (not re.fullmatch('[0-9a-f]{64}', x)) for k, x in pins.items())):
        raise Refused('Invalid knowledge source pins')
    h = v['hardware_summary']
    keys = {'knowledge.schema', 'knowledge.graph_digest', 'knowledge.evidence_class', 'knowledge.cost_model', 'knowledge.objective', 'knowledge.constraints', 'knowledge.learning', 'knowledge.gaps', 'knowledge.status'}
    fixed = {'knowledge.schema': CONTEXT_SCHEMA, 'knowledge.evidence_class': 'SECONDARY_AI_RESEARCH_NOT_ALLOCATION', 'knowledge.objective': 'FINITE_HORIZON_WORKLOAD_QUEUE_EXECUTION_PLUS_MOVE_COMMUNICATION_COST', 'knowledge.constraints': 'OWNER_ADMISSION_SEMANTIC_PINS_DIRECTED_LINKS', 'knowledge.learning': 'VERIFIED_OUTCOMES_PROFILE_SPECIFIC', 'knowledge.status': 'ADVISORY_ONLY_NO_AUTOMATIC_PHYSICAL_PLACEMENT'}
    if not isinstance(h, dict) or set(h) != keys or h.get('knowledge.graph_digest') != v['graph_digest'] or any((h.get(k) != x for k, x in fixed.items())) or (h.get('knowledge.cost_model') not in {'PROFILE_CONDITIONAL_SOURCE_PRESENT_NOT_RUNTIME_PROOF', 'PROFILE_CONDITIONAL_PROPOSED'}):
        raise Refused('Invalid knowledge hardware summary')
    vocab = {'GPU-ADMISSION', 'HSWM-NOT-CONNECTED', 'KV-RUNTIME', 'NETWORK-MODEL', 'PEAK-MEMORY-LEARNING', 'TRANSITION-DEFERRED'}
    if not isinstance(h['knowledge.gaps'], str) or not set(filter(None, h['knowledge.gaps'].split(','))) <= vocab:
        raise Refused('Invalid knowledge gap vocabulary')
    try:
        raw = json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    except (TypeError, ValueError) as x:
        raise Refused('Invalid knowledge context encoding') from x
    if len(raw) > MAX_CONTEXT_BYTES:
        raise Refused('Knowledge proposer context exceeds bound')
    return dict(h)

def proposer_context(g, root=ROOT):
    n = _map(g)
    status = {x['uid'].rsplit(':', 1)[-1]: x['status'] for x in n.values() if x['type'] == 'DesignFeature'}
    if not {'conditional-cost', 'constraint-planner', 'outcome-loop'} <= set(status):
        raise Refused('Required knowledge features missing')
    d = _digest(g)
    gaps = ','.join(sorted((x['uid'].rsplit(':', 1)[-1].upper() for x in n.values() if x['type'] == 'Gap')))
    v = {'schema': CONTEXT_SCHEMA, 'advisory_only': True, 'graph_digest': d, 'source_pins': {x['uid']: x['sha256'] for x in n.values() if x['type'] == 'Source'}, 'hardware_summary': {'knowledge.schema': CONTEXT_SCHEMA, 'knowledge.graph_digest': d, 'knowledge.evidence_class': 'SECONDARY_AI_RESEARCH_NOT_ALLOCATION', 'knowledge.cost_model': 'PROFILE_CONDITIONAL_' + status['conditional-cost'], 'knowledge.objective': 'FINITE_HORIZON_WORKLOAD_QUEUE_EXECUTION_PLUS_MOVE_COMMUNICATION_COST', 'knowledge.constraints': 'OWNER_ADMISSION_SEMANTIC_PINS_DIRECTED_LINKS', 'knowledge.learning': 'VERIFIED_OUTCOMES_PROFILE_SPECIFIC', 'knowledge.gaps': gaps, 'knowledge.status': 'ADVISORY_ONLY_NO_AUTOMATIC_PHYSICAL_PLACEMENT'}}
    validate_context(v)
    return v

def _relation_properties(edge):
    provenance = {key: edge[key] for key in ('authority', 'status', 'source_ref', 'evidence') if key in edge}
    value = {key: item for key, item in edge.items() if key not in {'uid', 'source', 'target', 'type'}}
    value['description'] = json.dumps({'schema': 'omc-rebalance-knowledge-meaning/1', 'type': edge['type'], 'provenance': provenance}, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    value['participants'] = [{'role': 'source', 'uid': edge['source']}, {'role': 'target', 'uid': edge['target']}, {'role': 'evidence', 'uid': edge['source_ref']}]
    return value

def project(g):
    return {'nodes': [{'uid': n['uid'], 'properties': {k: v for k, v in n.items() if k != 'uid'}} for n in sorted(g['nodes'], key=lambda x: x['uid'])], 'relations': [{'uid': e['uid'], 'from_uid': e['source'], 'to_uid': e['target'], 'type': e['type'], 'properties': _relation_properties(e)} for e in sorted(g['edges'], key=lambda x: x['uid'])]}

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    s = p.add_subparsers(dest='command', required=True)
    s.add_parser('check')
    q = s.add_parser('query')
    m = q.add_mutually_exclusive_group(required=True)
    m.add_argument('--resource')
    m.add_argument('--question')
    s.add_parser('project')
    s.add_parser('proposer-context')
    a = p.parse_args(argv)
    try:
        g = load_checked()
        r = {'ok': True, 'nodes': len(g['nodes']), 'edges': len(g['edges']), 'scope': g['scope']} if a.command == 'check' else query(g, a.resource, a.question) if a.command == 'query' else project(g) if a.command == 'project' else proposer_context(g)
        print(json.dumps(r, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False))
        return 0
    except (Refused, OSError, KeyError, TypeError, ValueError) as x:
        print(json.dumps({'ok': False, 'error': str(x)}, ensure_ascii=False, sort_keys=True))
        return 2
if __name__ == '__main__':
    raise SystemExit(main())
