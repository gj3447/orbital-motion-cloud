"""Competency queries and negative SHACL fixtures for the HOH session graph."""
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from .hoh_entry import ENDPOINT, ROOT, instant, model, project, require

QUESTIONS = ('automatic-role', 'current-browser', 'browser-work-requires', 'native-work-requires',
             'entry-grants-native', 'hoh-analogy', 'hoh-open-roles', 'bhgman-trinity')


def dependencies():
    try:
        from rdflib import Graph
        from pyshacl import validate
    except ImportError:
        python = Path(os.environ.get('OMC_GRAPH_PYTHON', ROOT.parent/'THE_GREAT_FLOW/.cache/graph-engineering/.venv/bin/python'))
        require(python.is_file() and python.absolute() != Path(sys.executable).absolute(),
                'Use the pinned OMC graph Python environment')
        os.execv(str(python), [str(python), str(ROOT/'cli.py'), *sys.argv[1:]])
    return Graph, validate


def rdf(*parts):
    graph, _ = dependencies()
    result = graph()
    for part in parts:
        result.parse(data=json.dumps(part), format='json-ld')
    return result


def query(parts, name):
    require(name in QUESTIONS, 'Unknown competency question')
    statements = [n['sh:select'] for n in parts[0]['@graph'] if
                  n['@id'] == 'e:question:' + name and n['@type'] == 'sh:SPARQLSelectExecutable']
    require(len(statements) == 1, 'Missing or ambiguous competency question')
    return sorted(str(row.id) for row in rdf(*parts).query(statements[0]))


def source_pins(policy):
    nodes = {n['@id']: n for n in policy['@graph']}
    require(len(nodes) == len(policy['@graph']), 'Duplicate contract UID')
    refs = set()
    for node in nodes.values():
        edges = node.get('source', [])
        for target in ([edges] if isinstance(edges, str) else edges):
            require(target in nodes, 'Unresolved provenance link')
            if target.startswith('https://'):
                refs.add(target)
    result = {}
    for ref in sorted(refs):
        m = re.fullmatch(r'https://github.com/gj3447/(HOH|orbital-motion-cloud|bhgman)/blob/([0-9a-f]{40})/([\w./-]+)(?:#L([1-9][0-9]*))?', ref)
        require(m and '..' not in Path(m[3]).parts, 'Invalid owner source reference')
        expected = nodes[ref].get('sha256')
        require(isinstance(expected, str) and re.fullmatch('[0-9a-f]{64}', expected), 'Missing source pin')
        repo = ROOT if m[1] == 'orbital-motion-cloud' else ROOT.parent/m[1]
        if not (repo/'.git').exists() or subprocess.run(
                ['git','-C',str(repo),'cat-file','-e', m[2]+'^{commit}'], capture_output=True).returncode:
            result[ref] = 'NOT_HYDRATED'
        else:
            git = subprocess.run(['git', '-C', str(repo), 'show', m[2] + ':' + m[3]], capture_output=True)
            require(git.returncode == 0 and hashlib.sha256(git.stdout).hexdigest() == expected and
                    (not m[4] or int(m[4]) <= len(git.stdout.splitlines())), 'Owner source bytes or anchor differ')
            result[ref] = 'PINNED_BYTES_MATCH'
    return result


def check():
    graph, validate = dependencies()
    policy, _ = model()
    for uid in ('e:user-request', 'e:trinity-source', 'e:trinity-clarification'):
        source = next(node for node in policy['@graph'] if node['@id'] == uid)
        path = (ROOT / source['path']).resolve()
        require(path.is_relative_to(ROOT) and hashlib.sha256(path.read_bytes()).hexdigest() == source['sha256']
                and source['authority'] == 'USER_PRIMARY', 'User source pin differs')
    shapes = graph().parse(ROOT/'graph/hoh-entry.shacl.ttl', format='turtle')
    observed = '2026-12-06T00:00:00Z'
    sample = {'source':ENDPOINT,'observedAt':observed,'sessions':[
        {'id':'1'*64, 'current':True, 'expiresAt':'2026-12-07T00:00:00Z', 'lastSeenAt':observed}]}
    view = project(sample, now=instant(observed))
    ns = 'urn:omc:hoh-entry:'
    expected = {'hoh-analogy':['bhgman:trinity:spirit'], 'hoh-open-roles':[],
                'bhgman-trinity':['bhgman:trinity:'+r for r in ('father','son','spirit')], 'automatic-role':['browser-session'],
                'current-browser':[view['@graph'][1]['@id'].removeprefix('e:')],
                'browser-work-requires':['contribution-consent','owner-lease'],
                'native-work-requires':['owner-profile-acceptance','session-device-binding'], 'entry-grants-native':[]}
    for name, ids in expected.items():
        require(query([policy, view], name) == [i if i.startswith('bhgman:') else ns + i for i in ids], 'Wrong competency answer: ' + name)
    passed, _, report = validate(rdf(policy, view), shacl_graph=shapes)
    require(passed, str(report))
    mutations = [
        ('the analogy concerns HOH itself', 'e:TheologicalAnalogy', 'e:subject', {'@id':'e:browser-session'}),
        ('three roles must retain their source definitions', 'urn:bhgman:trinity-contract:Person', 'e:statedAs', 'unassigned'),
        ('entry cannot grant native dispatch', 'e:EntryRule', 'grantsNativeDispatch', True),
        ('stale entry cannot attest use', 'e:Snapshot', 'state', 'e:stale'),
        ('expired snapshot cannot claim freshness', 'e:Snapshot', 'asOf', '2026-12-06T00:01:00Z'),
        ('session cannot become a native worker', 'e:BrowserSessionNode', 'appliesRole', 'e:native-profile'),
        ('session requires its own witness', 'e:Snapshot', 'evidence', []),
        ('expired witness cannot attest use', 'e:SessionEvidence', 'expiresAt', observed),
        ('session cannot assert physical identity', 'e:BrowserSessionNode', 'http://www.w3.org/2002/07/owl#sameAs', {'@id':'urn:host:guest'}),
    ]
    for name, kind, field, value in mutations:
        contract, example = copy.deepcopy(policy), copy.deepcopy(view)
        next(n for n in contract['@graph'] + example['@graph'] if n['@type'] == kind)[field] = value
        conforms, _, _ = validate(rdf(contract, example), shacl_graph=shapes)
        require(not conforms, 'SHACL accepted ' + name)
    return {'ok':True, 'shacl':True, 'source_pins':source_pins(policy), 'competency_questions':list(QUESTIONS),
            'rejected_cases':[row[0] for row in mutations], 'scope':'CONTRACT_AND_SYNTHETIC_OBSERVATION'}
