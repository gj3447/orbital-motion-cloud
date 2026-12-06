"""OMC responsibilities under the bhgman constitution. Classification never grants a capability."""
import argparse
import ast
import hashlib
import itertools
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from . import resource_judgment as judgment
from .placement import require

ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / 'graph/omc-trinity.jsonld'
NS = 'omc:trinity:'
PERSON = 'bhgman:trinity:'
ROLES = {'father':'성부', 'son':'성자', 'spirit':'성령'}


def load():
    return json.loads(MODEL.read_bytes())


def areas(model):
    return [row for row in model['@graph'] if row['type'] == 'Area']


def categories(model, selected=None):
    people = {n['id']:n for n in model['@graph'] if n['type'] == 't:Person'}
    result = []
    for role, label in ROLES.items():
        if selected and selected not in (label, role):
            continue
        uid = PERSON + role
        entries = [{'area':a['id'][len(NS):], 'label':a['label'],
                    'parts':[{'path':p['path'], 'symbol':p['symbol'], 'responsibility':p['label']}
                             for p in a['parts'] if p['role'] == uid]} for a in areas(model)]
        result.append({'role':uid, 'label':label, 'responsibility':people[uid]['description'], 'areas':entries})
    return {'authority':'SECONDARY_AI', 'roles':result}


def native_tables():
    p = subprocess.run(['node', str(ROOT/'scripts/trinity_native.mjs')], input=json.dumps(judgment.INPUTS),
                       text=True, capture_output=True, timeout=15)
    require(p.returncode == 0, 'Pinned HSWM Boolean evaluator unavailable: ' + p.stderr[:350])
    result = json.loads(p.stdout)
    require(result['program_sha256'] == judgment.compiled_program()[0], 'Native and loaded OMC program revisions differ')
    return result


def native_outcome(native, domain, bits):
    index = int(''.join('1' if bit else '0' for bit in bits), 2)
    matches = [name for name in judgment.OUTCOMES[domain] if native['tables'][domain+'.'+name][index] == '1']
    require(len(matches) == 1, 'Native evaluation has no unique decision')
    return matches[0]


def review_disk(node_name, requested, catalog):
    from . import program_launch, launch_pool
    catalog = program_launch.validate(program_launch.load(catalog or program_launch.DEFAULT))
    node = catalog['nodes'][node_name]
    binding = node.get('physical_pool') or node.get('observed_pool')
    require(binding is not None, 'Node has no registered pool observation')
    launch_pool.check_binding(binding)
    view = launch_pool.assess(binding, requested, launch_pool.read_claims(binding), explain=True)
    proof = view['judgment']
    native = native_tables()
    bits = [proof['facts'][name] for name in judgment.INPUTS['disk']]
    require(native_outcome(native, 'disk', bits) == proof['outcome'], 'HSWM and OMC outcomes differ')
    return {'status': 'REVIEWED', 'area': NS+'disk',
            'father': {'role':PERSON+'father', 'node':node_name, 'authority':node['authority'],
                       'part':NS+'disk/launch_pool.assess',
                       'scope':'READ_ONLY', 'binding':'WRITER' if node.get('physical_pool') else 'OBSERVATION_ONLY',
                       'reservation_created':False},
            'spirit': {'role':PERSON+'spirit', 'pool_uid':view['pool_uuid'], 'observed_at':view['observed_at'],
                       'part':NS+'disk/launch_pool.observe_pool',
                       'capacity_bytes':view['capacity_bytes'], 'used_bytes_estimate':view['used_bytes_estimate'],
                       'committed_bytes':view['committed_bytes'], 'requested_bytes':requested},
            'son': {'role':PERSON+'son', 'part':NS+'disk/resource_judgment.pool_headroom',
                    **proof, 'native_evaluation':'MATCH',
                    'native_source_sha256':native['native_source_sha256']}}


def diagnose_program(name, catalog, node=None):
    """Use the normal planner and report physical pool evidence under its registered scope."""
    from . import launch_pool, program_launch
    registry = program_launch.validate(program_launch.load(catalog or program_launch.DEFAULT))
    plan = program_launch.plan(registry, name, on=node)
    pools = launch_pool.status(registry)
    candidates = []
    for row in plan['candidates']:
        owner = registry['nodes'][row['node']]
        pool = owner.get('physical_pool') or {}
        candidates.append({
            'node': row['node'], 'eligible': row['eligible'], 'reason': row.get('reason'),
            'owner_admission': row.get('owner_admission'), 'registered_writer_pool': pool.get('pool_uuid'),
        })
    return {'program': name, 'status': plan['status'], 'selected': plan['selected'],
            'requested_memory_bytes': plan['memory_bytes'],
            'requested_disk_bytes': registry['programs'][name].get('max_disk_bytes'),
            'candidates': candidates, 'pool_status': pools, 'reservation_created': False}


def verify_symbols(model):
    """Resolve source anchors without importing executors or calling any registered tool."""
    parsed, ids = {}, set()
    for area in areas(model):
        require(area['id'] not in ids, 'Duplicate area')
        ids.add(area['id'])
        for part in area['parts']:
            require(part['id'] not in ids, 'Duplicate part')
            ids.add(part['id'])
            relative = Path(part['path'])
            path = ROOT/relative
            require(not relative.is_absolute() and path.resolve() == path and path.is_file(),
                    'Missing or indirect local implementation: '+part['path'])
            if path not in parsed:
                if path.suffix == '.py':
                    tree = ast.parse(path.read_bytes())
                    kinds = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
                    names = {n.name for n in tree.body if isinstance(n, kinds)}
                    names.update(n.name+'.'+m.name for n in tree.body if isinstance(n, ast.ClassDef)
                                 for m in n.body if isinstance(m, kinds))
                else:
                    require(path.suffix == '.mjs', 'Unsupported source anchor')
                    names = set(re.findall(r'^(?:export )?(?:async )?function (\w+)\(',path.read_text(),re.M))
                parsed[path] = names
            require(part['symbol'] in parsed[path], 'Missing implementation: '+part['path']+'#'+part['symbol'])


def verify_decision_bindings(model):
    """Require each area to bind a Son symbol that consumes its own controller group."""
    for area in areas(model):
        domain = area.get('controllerGroup')
        require(domain in judgment.INPUTS and area['id'] == NS + domain and
                area.get('program') == 'omc:program:resource-verdicts', 'Missing area program')
        bound = [p for p in area['parts'] if p['id'] == area.get('decisionPart') and p['role'] == PERSON+'son']
        require(len(bound) == 1, 'Missing decision implementation: ' + domain)
        part = bound[0]
        path = ROOT/part['path']
        require(path.suffix == '.py', 'Decision implementation has no domain call: ' + domain)
        tree = ast.parse(path.read_bytes())
        function = next((f for f in tree.body if isinstance(f, ast.FunctionDef) and f.name == part['symbol']), None)
        require(function is not None and any(isinstance(call, ast.Call) and
                isinstance(call.func, ast.Name) and call.func.id == 'verdict' and call.args and
                isinstance(call.args[0], ast.Constant) and call.args[0].value == domain
                for call in ast.walk(function)), 'Decision implementation has no domain call: ' + domain)


def public_commands():
    """Read the literal first-argument branches of the native CLI entry point."""
    main = next(n for n in ast.parse((ROOT/'cli.py').read_bytes()).body if isinstance(n, ast.FunctionDef) and n.name == 'main')
    commands = set()
    for cmp in (n for n in ast.walk(main) if isinstance(n, ast.Compare) and len(n.ops) == 1):
        field, target = ast.unparse(cmp.left), cmp.comparators[0]
        if field in ('sys.argv[1]', 'sys.argv[1:2]') and isinstance(cmp.ops[0], ast.Eq):
            literal = ast.literal_eval(target)
            commands.add(literal if isinstance(literal, str) else literal[0])
        elif field == 'command' and isinstance(cmp.ops[0], ast.NotIn) and isinstance(target, ast.Set):
            commands.update(ast.literal_eval(target))
    return commands


def development_work(model, key):
    uid = 'urn:omc:development-plan:'+key
    plan = json.loads((ROOT/'graph/development-plan.jsonld').read_bytes())
    item = next((row for row in plan['@graph'] if row['id'] == uid and row['type'] == 'WorkItem'), None)
    require(item is not None, 'Unknown development work item: '+key)
    return {'work_id':uid, 'label':item['label'], 'owner':item['assignedTo'],
            'areas':[a['id'] for a in areas(model) if uid in a.get('workItem', [])],
            'status_command':'omc development bhgman '+key}


def check(model):
    try:
        from rdflib import Graph
        from pyshacl import validate
    except ImportError:
        python = Path(os.environ.get('OMC_GRAPH_PYTHON', ROOT.parent/'THE_GREAT_FLOW/.cache/graph-engineering/.venv/bin/python'))
        require(python.is_file() and python.absolute() != Path(sys.executable).absolute(), 'Pinned graph Python required')
        os.execv(str(python), [str(python), str(ROOT/'cli.py'), 'trinity', 'check'])
    data = Graph().parse(data=json.dumps(model), format='json-ld')
    shapes = Graph().parse(ROOT/'graph/omc-trinity.shacl.ttl', format='turtle')
    ok, _, report = validate(data, shacl_graph=shapes)
    require(ok, str(report))
    # A complete-looking category with its judgment assigned to a tool is invalid.
    from rdflib import URIRef
    role_edge = URIRef(NS+'role')
    judgment_part = URIRef(NS+'disk/resource_judgment.pool_headroom')
    data.set((judgment_part, role_edge, URIRef(PERSON+'spirit')))
    conforms, _, _ = validate(data, shacl_graph=shapes)
    require(not conforms, 'SHACL accepted a disk category without its judgment owner')
    data.set((judgment_part, role_edge, URIRef(PERSON+'son')))
    verify_symbols(model)
    plan = json.loads((ROOT/'graph/development-plan.jsonld').read_bytes())
    work_ids = {row['id'] for row in plan['@graph'] if row['type'] == 'WorkItem'}
    require({w for a in areas(model) for w in a.get('workItem', [])} == work_ids, 'Development work links differ')
    registered = {c.split()[0] for a in areas(model) for c in a['commands']}
    require(registered == public_commands(), 'CLI coverage mismatch: '+str(sorted(registered ^ public_commands())))
    roles = {p['id']:p for p in model['@graph'] if p['type'] == 't:Person'}
    require(set(roles) == {PERSON+k for k in ROLES}, 'Constitutional role identity differs')
    classification = next(n for n in model['@graph'] if n['id'] == NS+'catalog')
    require(classification['authority'] == 'SECONDARY_AI', 'Classification attribution differs')
    raw = next(n for n in model['@graph'] if n['id'] == NS+'request')
    require(raw['authority'] == 'USER_PRIMARY' and raw['id'] in classification['source'] and
            hashlib.sha256((ROOT/raw['path']).read_bytes()).hexdigest() == raw['sha256'], 'User source pin differs')
    sources = {p['source'] for p in roles.values()}
    require(len(sources) == 1 and sources.issubset(classification['source']), 'Constitution source differs')
    source = next(n for n in model['@graph'] if n['id'] in sources)
    ref = re.fullmatch(r'https://github.com/gj3447/bhgman/blob/([a-f0-9]{40})/CONSTITUTION.md#article-1', source['id'])
    require(ref is not None, 'An exact bhgman constitution revision is required')
    owner = ROOT.parent/'bhgman'
    owner_status = 'NOT_HYDRATED'
    if (owner/'.git').exists():
        blob = subprocess.run(['git','-C',str(owner),'show',ref[1]+':CONSTITUTION.md'], capture_output=True, check=True).stdout
        require(hashlib.sha256(blob).hexdigest() == source['sha256'], 'Constitution bytes differ')
        owner_status = 'PINNED_BYTES_MATCH'
    verify_decision_bindings(model)
    groups = [a['controllerGroup'] for a in areas(model)]
    require(sorted(groups) == sorted(judgment.INPUTS), 'Domain program does not cover the registered areas')
    bindings = data.query('''SELECT ?g WHERE {
        ?area <omc:trinity:controllerGroup> ?g ; <omc:trinity:program> ?p .
        ?p <urn:bhgman:trinity-contract:ownedBy> <bhgman:trinity:son> }''')
    require(sorted(str(row.g) for row in bindings) == sorted(groups), 'Wrong domain knowledge owner')
    native = native_tables()
    count = 0
    for domain, names in judgment.INPUTS.items():
        for values in itertools.product((False, True), repeat=len(names)):
            actual = judgment.verdict(domain, dict(zip(names,values)))
            require(actual == native_outcome(native, domain, values), 'Native decision differs: '+domain)
            count += 1
    return {'ok':True, 'shacl':True, 'areas':len(areas(model)), 'parts':sum(len(a['parts']) for a in areas(model)),
            'commands':sorted(registered), 'constitution':owner_status,
            'bound_decision_areas':len(groups), 'native_input_vectors':count, 'program_sha256':native['program_sha256'],
            'scope':'CLASSIFICATION_SYMBOLS_AND_LOCAL_HSWM_RULE_EXECUTION'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action')
    sub.add_parser('list').add_argument('--role', choices=[*ROLES, *ROLES.values()])
    sub.add_parser('show').add_argument('area', help='area key, e.g. disk, memory, routing or hoh')
    sub.add_parser('work', help='Resolve a development work item to its responsible areas').add_argument('key')
    sub.add_parser('locate', help='Find classified responsibilities for a source file or symbol').add_argument('source',
                   help='Owner-relative path, optionally followed by #symbol')
    sub.add_parser('graph', help='Export the role map as JSON-LD')
    sub.add_parser('check', help='Check role, source and native program bindings')
    review = sub.add_parser('review', help='Review live physical pool admission; no reservation or recovery')
    review.add_argument('--node', required=True)
    review.add_argument('--bytes', type=int, required=True)
    review.add_argument('--catalog', type=Path)
    diagnose = sub.add_parser('diagnose', help='Check batch admission alongside independently registered physical pools')
    diagnose.add_argument('program')
    diagnose.add_argument('--node')
    diagnose.add_argument('--catalog', type=Path)
    args = parser.parse_args(argv)
    try:
        model = load()
        if args.action == 'diagnose':
            result = diagnose_program(args.program, args.catalog, args.node)
        elif args.action == 'review':
            result = review_disk(args.node, args.bytes, args.catalog)
        elif args.action == 'check':
            result = check(model)
        elif args.action == 'graph':
            result = model
        elif args.action == 'work':
            result = development_work(model, args.key)
        elif args.action == 'show':
            matches = [a for a in areas(model) if a['id'] == NS+args.area]
            require(len(matches) == 1, 'Unknown area: '+args.area)
            result = matches[0]
        elif args.action == 'locate':
            path, marker, symbol = args.source.partition('#')
            matches = [{'area':area['id'], **part} for area in areas(model) for part in area['parts']
                       if part['path'] == path and (not marker or part['symbol'] == symbol)]
            result = {'status':'CLASSIFIED' if matches else 'UNCLASSIFIED', 'matches':matches}
        else:
            result = categories(model, getattr(args,'role',None))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print(json.dumps({'status':'UNAVAILABLE', 'reason':str(error)[:500]}, ensure_ascii=False))
        return 2
