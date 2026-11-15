"""DCAT/PROV acquisition graph, actual SHACL validation and SPARQL consumers."""
from pathlib import Path
import json
import os
import hashlib

from rdflib import Graph, Literal, Namespace, RDF, URIRef, XSD
from rdflib.compare import isomorphic
from pyshacl import validate

from scripts.ailab_import import ROOT, atomic, digest, now, read

EX = Namespace('https://github.com/gj3447/orbital_motion_cloud/ns/ailab-import#')
PROV = Namespace('http://www.w3.org/ns/prov#')
DCAT = Namespace('http://www.w3.org/ns/dcat#')
DCT = Namespace('http://purl.org/dc/terms/')


def build(importer):
    g = Graph()
    for name, ns in [('ai', EX), ('prov', PROV), ('dcat', DCAT), ('dct', DCT)]:
        g.bind(name, ns)
    owner = URIRef('https://github.com/' + importer.config['organization'])
    agent = URIRef('urn:omc:ailab-import:collector')
    g.add((owner, RDF.type, PROV.Organization))
    g.add((agent, RDF.type, PROV.SoftwareAgent))
    for repo in importer.inventory['repos']:
        uid = URIRef(f'urn:github:repository:{repo["id"]}')
        g.add((uid, RDF.type, EX.Repository))
        g.add((uid, RDF.type, DCAT.DatasetSeries))
        g.add((uid, RDF.type, PROV.Entity))
        g.add((uid, DCT.identifier, Literal(repo['id'], datatype=XSD.integer)))
        g.add((uid, EX.fullName, Literal(repo['full_name'])))
        g.add((uid, DCT.publisher, owner))
        g.add((uid, EX.authority, Literal('SOURCE_DOCUMENT')))
        g.add((uid, DCT.source, URIRef('https://github.com/' + repo['full_name'])))
        entry = repo.get('catalog_entry') or {}
        if entry.get('program'):
            g.add((uid, EX.catalogProgram, Literal(entry['program'])))
        for relation in entry.get('relations', []):
            if not isinstance(relation, dict) or not relation.get('target') or not relation.get('type'):
                continue
            key = hashlib.sha256(json.dumps([repo['id'], importer.inventory.get('catalog_commit'), relation], sort_keys=True).encode()).hexdigest()
            claim = URIRef('urn:omc:ailab:catalog-relation:' + key)
            g.add((claim, RDF.type, EX.CatalogRelation))
            g.add((claim, RDF.type, PROV.Entity))
            g.add((claim, EX.subject, uid))
            g.add((claim, EX.predicateName, Literal(relation['type'])))
            g.add((claim, EX.targetName, Literal(relation['target'])))
            targets = [r for r in importer.inventory['repos'] if relation['target'] in (r['name'], r['full_name'])]
            if len(targets) == 1:
                g.add((claim, EX.object, URIRef(f'urn:github:repository:{targets[0]["id"]}')))
            g.add((claim, EX.authority, Literal('SOURCE_REPORTED')))
            g.add((claim, EX.sourceReview, Literal(relation.get('review', entry.get('prov', {}).get('review', 'UNSPECIFIED')))))
            g.add((claim, EX.sourceConfidence, Literal(relation.get('confidence', 'UNSPECIFIED'))))
            g.add((claim, EX.sourceRevision, Literal(importer.inventory.get('catalog_commit', 'UNKNOWN'))))
            g.add((claim, EX.sourceRecord, Literal(json.dumps(relation, ensure_ascii=False, sort_keys=True))))
            g.add((claim, DCT.source, URIRef(f'https://github.com/{importer.config["organization"]}/AILAB_DASHBOARD/blob/{importer.inventory.get("catalog_commit", "HEAD")}/graph/catalog.json')))
        state = importer.state(repo)
        history = state['components'].get('history', {})
        if history.get('status') == 'VERIFIED':
            record = read(history['manifest'])
            if record.get('repo_id') != repo['id']:
                raise ValueError('HISTORY_MANIFEST_IDENTITY_MISMATCH')
            if not Path(history['git_directory']).is_dir():
                raise ValueError('HISTORY_BYTES_MISSING')
            if hashlib.sha256(json.dumps(record['refs'], sort_keys=True).encode()).hexdigest() != history['version']:
                raise ValueError('HISTORY_REF_DIGEST_MISMATCH')
            capture = URIRef(f'{uid}:git-capture:{history["version"]}')
            g.add((capture, RDF.type, EX.GitCapture))
            g.add((capture, RDF.type, PROV.Entity))
            g.add((capture, EX.repository, uid))
            g.add((capture, EX.authority, Literal('SOURCE_DOCUMENT')))
            g.add((capture, EX.sha256, Literal(digest(history['manifest']))))
            g.add((capture, DCT.source, URIRef(record['origin'])))
            g.add((capture, EX.gitDirectory, URIRef(Path(history['git_directory']).as_uri())))
            g.add((capture, PROV.generatedAtTime, Literal(history['observed_at'], datatype=XSD.dateTime)))
            for ref, sha in record['refs'].items():
                reference = URIRef(str(capture) + ':ref:' + hashlib.sha256(ref.encode()).hexdigest())
                g.add((reference, RDF.type, EX.GitReference))
                g.add((reference, EX.capture, capture))
                g.add((reference, EX.refName, Literal(ref)))
                g.add((reference, EX.objectId, Literal(sha)))
            commit = record['refs'].get('refs/heads/' + repo.get('default_branch', 'main'))
            if commit:
                snapshot = URIRef(f'{uid}:commit:{commit}')
                g.add((snapshot, RDF.type, EX.GitSnapshot))
                g.add((snapshot, DCAT.inSeries, uid))
                g.add((snapshot, EX.commit, Literal(commit)))
                g.add((snapshot, PROV.wasDerivedFrom, capture))
                g.add((snapshot, EX.authority, Literal('SOURCE_DOCUMENT')))
        for component in ('source', 'metadata', 'history', 'extras', 'assets'):
            value = state['components'].get(component, {})
            observation = URIRef(f'{uid}:observation:{component}')
            g.add((observation, RDF.type, EX.Observation))
            g.add((observation, EX.observes, uid))
            g.add((observation, EX.component, Literal(component)))
            status = value.get('status', 'NOT_COLLECTED')
            if value.get('last_refresh_error'):
                status = 'REFRESH_FAILED_PREVIOUS_AVAILABLE'
            g.add((observation, EX.status, Literal(status)))
            g.add((observation, EX.authority, Literal('SYSTEM_OBSERVATION')))
            stamp = value.get('checked_at', value.get('observed_at', importer.inventory['observed_at']))
            g.add((observation, PROV.generatedAtTime, Literal(stamp, datatype=XSD.dateTime)))
        source = state['components'].get('source', {})
        if source.get('status') != 'VERIFIED':
            continue
        manifest_path = Path(source['manifest'])
        manifest = read(manifest_path)
        if not manifest or manifest['repo_id'] != repo['id'] or manifest['commit'] != source['commit']:
            raise ValueError('SOURCE_MANIFEST_IDENTITY_MISMATCH')
        snapshot = URIRef(f'{uid}:commit:{source["commit"]}')
        distribution = URIRef(f'{snapshot}:files')
        activity = URIRef(f'{snapshot}:acquisition')
        g.add((snapshot, RDF.type, EX.Snapshot))
        g.add((snapshot, RDF.type, DCAT.Dataset))
        g.add((snapshot, RDF.type, PROV.Entity))
        g.add((snapshot, DCAT.inSeries, uid))
        g.add((snapshot, EX.commit, Literal(source['commit'])))
        g.add((snapshot, EX.authority, Literal('SOURCE_DOCUMENT')))
        g.add((snapshot, DCT.source, URIRef(manifest['origin'])))
        g.add((snapshot, PROV.wasGeneratedBy, activity))
        g.add((activity, RDF.type, PROV.Activity))
        g.add((activity, PROV.wasAssociatedWith, agent))
        g.add((activity, PROV.used, uid))
        g.add((activity, PROV.endedAtTime, Literal(source['observed_at'], datatype=XSD.dateTime)))
        g.add((snapshot, DCAT.distribution, distribution))
        g.add((distribution, RDF.type, DCAT.Distribution))
        g.add((distribution, EX.sha256, Literal(digest(manifest_path))))
        g.add((distribution, EX.fileCount, Literal(len(manifest['files']), datatype=XSD.integer)))
        g.add((distribution, DCAT.byteSize, Literal(manifest['bytes'], datatype=XSD.integer)))
        g.add((distribution, EX.verification, Literal(manifest['verification'])))
        # Private file URIs remain in the private artifact store; never publish them.
        g.add((distribution, DCAT.downloadURL, URIRef(manifest_path.as_uri())))
        for key in ('lfs_pointers', 'submodules', 'links', 'archive_omitted_paths', 'excluded_paths'):
            g.add((distribution, EX[key + 'Count'], Literal(len(manifest.get(key, [])), datatype=XSD.integer)))
    for asset in read(importer.root / 'assets.json', {}).get('locators', []):
        locator_id = hashlib.sha256((asset['source_path'] + ':' + asset['sha256']).encode()).hexdigest()
        uid = URIRef(f'urn:github:repository:{asset["repo_id"]}:commit:{asset["commit"]}:locator:{locator_id}')
        snapshot = URIRef(f'urn:github:repository:{asset["repo_id"]}:commit:{asset["commit"]}')
        g.add((uid, RDF.type, EX.DataLocator))
        g.add((uid, PROV.wasDerivedFrom, snapshot))
        g.add((uid, EX.sha256, Literal(asset['sha256'])))
        g.add((uid, EX.sourcePath, Literal(asset['source_path'])))
        g.add((uid, EX.status, Literal(asset['state'])))
    lfs = read(importer.root / 'lfs/index.json', {})
    for oid, value in lfs.get('objects', {}).items():
        node = URIRef('urn:omc:ailab:lfs:' + oid)
        g.add((node, RDF.type, EX.LfsObject))
        g.add((node, EX.sha256, Literal(oid)))
        g.add((node, EX.status, Literal(value['status'])))
        g.add((node, EX.expectedByteSize, Literal(value['bytes'], datatype=XSD.integer)))
        if value['status'] == 'VERIFIED':
            path = Path(value['path'])
            if not path.is_file() or path.stat().st_size != value['bytes']:
                raise ValueError('LFS_BYTES_MISSING')
            g.add((node, RDF.type, DCAT.Distribution))
            g.add((node, EX.fileCount, Literal(1, datatype=XSD.integer)))
            g.add((node, DCAT.byteSize, Literal(value['bytes'], datatype=XSD.integer)))
            g.add((node, DCAT.downloadURL, URIRef(path.as_uri())))
    for rid, record in lfs.get('repositories', {}).items():
        for item in record['files']:
            key = hashlib.sha256((rid + ':' + record['history_version'] + ':' + item['name'] + ':' + item['oid']).encode()).hexdigest()
            node = URIRef('urn:omc:ailab:lfs-binding:' + key)
            g.add((node, RDF.type, EX.LfsBinding))
            g.add((node, EX.repository, URIRef('urn:github:repository:' + rid)))
            g.add((node, EX.object, URIRef('urn:omc:ailab:lfs:' + item['oid'])))
            g.add((node, EX.gitCaptureVersion, Literal(record['history_version'])))
            g.add((node, EX.sourcePath, Literal(item['name'])))
    deps = read(importer.root / 'dependencies/index.json', {})
    for binding in deps.get('bindings', []):
        key = hashlib.sha256(json.dumps([binding['parent_repository'],binding['parent_commit'],binding['path'],binding['commit']],ensure_ascii=False).encode()).hexdigest()
        node=URIRef('urn:omc:ailab:dependency:'+key)
        g.add((node,RDF.type,EX.DependencyCapture))
        for predicate,value in [('parentRepository',binding['parent_repository']),('parentCommit',binding['parent_commit']),('sourcePath',binding['path']),('commit',binding['commit']),('status',binding['status'])]:
            g.add((node,EX[predicate],Literal(value)))
        if binding.get('canonical_url'):g.add((node,DCT.source,URIRef(binding['canonical_url'])))
        if binding['status']=='VERIFIED':
            p=Path(binding['git_directory'])
            if not p.is_dir():raise ValueError('DEPENDENCY_BYTES_MISSING')
            g.add((node,EX.gitDirectory,URIRef(p.as_uri())))
    for state_path in (importer.root/'asset-state').glob('*.json'):
        state=read(state_path)
        for name,capture in state.get('current_captures',{}).items():
            p=Path(capture['path'])
            if not p.is_file() or digest(p)!=capture['sha256']:raise ValueError('CURRENT_CAPTURE_BYTES_MISMATCH')
            key=hashlib.sha256((state['key']+name+capture['sha256']).encode()).hexdigest()
            node=URIRef('urn:omc:ailab:current:'+key)
            g.add((node,RDF.type,EX.CurrentCapture));g.add((node,RDF.type,DCAT.Distribution))
            g.add((node,EX.repository,URIRef('urn:github:repository:'+str(state['repo_id']))))
            g.add((node,EX.sha256,Literal(capture['sha256'])))
            g.add((node,EX.declaredSha256,Literal(capture['declared_sha256'])))
            g.add((node,EX.comparison,Literal(capture['comparison'])))
            g.add((node,EX.verification,Literal(capture['consistency'])))
            g.add((node,EX.authority,Literal('SYSTEM_OBSERVATION')))
            g.add((node,EX.sourcePath,Literal(capture['source'])))
            g.add((node,EX.fileCount,Literal(1,datatype=XSD.integer)))
            g.add((node,DCAT.byteSize,Literal(capture['bytes'],datatype=XSD.integer)))
            g.add((node,DCAT.downloadURL,URIRef(p.as_uri())))
            g.add((node,PROV.generatedAtTime,Literal(capture['observed_at'],datatype=XSD.dateTime)))
    for kind, index, field in [('worktree', 'worktrees/index.json', 'worktrees'), ('database', 'databases/index.json', 'captures')]:
        for key, capture in read(importer.root/index, {}).get(field, {}).items():
            node=URIRef('urn:omc:ailab:'+kind+':'+hashlib.sha256((key+capture.get('sha256',capture.get('head',''))).encode()).hexdigest())
            g.add((node,RDF.type,EX.LocalCapture));g.add((node,RDF.type,PROV.Entity))
            for predicate,value in [('component',kind),('sourcePath',capture['path'] if kind=='worktree' else capture['container']+':'+capture['database']),
                                    ('status',capture['status']),('authority','SYSTEM_OBSERVATION')]:
                g.add((node,EX[predicate],Literal(value)))
            g.add((node,PROV.generatedAtTime,Literal(capture['observed_at'],datatype=XSD.dateTime)))
            if capture.get('head'):g.add((node,EX.commit,Literal(capture['head'])))
            if capture.get('consistency'):g.add((node,EX.verification,Literal(capture['consistency'])))
            path=capture.get('archive') if kind=='worktree' else capture.get('path')
            if capture['status']=='VERIFIED' and path:
                p=Path(path)
                if not p.is_file() or p.stat().st_size!=capture['bytes']:raise ValueError('LOCAL_CAPTURE_BYTES_MISSING')
                g.add((node,RDF.type,DCAT.Distribution))
                g.add((node,EX.sha256,Literal(capture['sha256'])))
                g.add((node,EX.fileCount,Literal(capture.get('files',capture.get('objects',1)),datatype=XSD.integer)))
                g.add((node,DCAT.byteSize,Literal(capture['bytes'],datatype=XSD.integer)))
                g.add((node,DCAT.downloadURL,URIRef(p.as_uri())))
    return g


def validate_graph(graph):
    conforms, report, message = validate(graph, shacl_graph=str(ROOT / 'graph/ailab-import.shacl.ttl'),
                                          inference='none', advanced=False, meta_shacl=True)
    if not conforms:
        raise ValueError('SHACL_FAILED: ' + message[:1500])
    return {'conforms': True, 'triples': len(graph)}


QUERIES = {
    'local': '''SELECT ?component ?sourcePath ?status ?sha ?method WHERE {
      ?capture a ai:LocalCapture; ai:component ?component; ai:sourcePath ?sourcePath; ai:status ?status .
      OPTIONAL { ?capture ai:sha256 ?sha } OPTIONAL { ?capture ai:verification ?method }
    } ORDER BY ?component ?sourcePath''',
    'current': '''SELECT ?repository ?sourcePath ?declaredSha ?sha ?method WHERE {
      ?capture a ai:CurrentCapture; ai:repository/ai:fullName ?repository; ai:sourcePath ?sourcePath;
        ai:declaredSha256 ?declaredSha; ai:sha256 ?sha; ai:verification ?method .
    } ORDER BY ?repository ?sourcePath''',
    'dependencies': '''SELECT ?parent ?path ?commit ?status WHERE {
      ?capture a ai:DependencyCapture; ai:parentRepository ?parent; ai:sourcePath ?path;
        ai:commit ?commit; ai:status ?status .
    } ORDER BY ?parent ?path''',
    'history': '''SELECT ?name ?refName ?objectId ?source WHERE {
      ?capture a ai:GitCapture; ai:repository/ai:fullName ?name; dct:source ?source .
      ?ref a ai:GitReference; ai:capture ?capture; ai:refName ?refName; ai:objectId ?objectId .
    } ORDER BY ?name ?refName''',
    'relations': '''SELECT ?name ?predicate ?targetName ?review ?confidence WHERE {
      ?claim a ai:CatalogRelation; ai:subject/ai:fullName ?name;
        ai:predicateName ?predicate; ai:targetName ?targetName;
        ai:sourceReview ?review; ai:sourceConfidence ?confidence .
    } ORDER BY ?name ?predicate ?targetName''',
    'coverage': '''SELECT ?component ?status (COUNT(?observation) AS ?count) WHERE {
      ?observation a ai:Observation; ai:component ?component; ai:status ?status .
    } GROUP BY ?component ?status ORDER BY ?component ?status''',
    'provenance': '''SELECT ?name ?commit ?source ?sha WHERE {
      ?repo a ai:Repository; ai:fullName ?name .
      ?snapshot a ai:Snapshot; dcat:inSeries ?repo; ai:commit ?commit; dct:source ?source;
        dcat:distribution/ai:sha256 ?sha .
    } ORDER BY ?name''',
    'gaps': '''SELECT ?name ?component ?status WHERE {
      ?observation a ai:Observation; ai:observes ?repo; ai:component ?component; ai:status ?status .
      ?repo ai:fullName ?name . FILTER(?status != "VERIFIED")
    } ORDER BY ?name ?component'''
}


def query(graph, question):
    result = graph.query(QUERIES[question], initNs={'ai': EX, 'prov': PROV, 'dcat': DCAT, 'dct': DCT})
    return [{str(key): value.toPython() for key, value in row.asdict().items()} for row in result]


def graph_command(importer, action, question):
    if action == 'schema':
        from types import SimpleNamespace
        fixture = SimpleNamespace(config={'organization': 'fixture'},
                                  inventory={'observed_at': '2026-10-27T00:00:00+00:00', 'repos': [{'id': 1, 'name': 'one', 'full_name': 'fixture/one'}]},
                                  root=ROOT / '.local/ailab/schema-fixture-not-written',
                                  state=lambda repo: {'components': {}})
        graph = build(fixture)
        validate_graph(graph)
        rows = query(graph, 'coverage')
        if len(rows) != 5 or any(r['count'] != 1 or r['status'] != 'NOT_COLLECTED' for r in rows):
            raise ValueError('SCHEMA_COMPETENCY_FAILURE')
        graph.set((URIRef('urn:github:repository:1'), EX.authority, Literal('USER_PRIMARY')))
        try:
            validate_graph(graph)
        except ValueError:
            return {'ok': True, 'shacl': True, 'scope': 'SHACL_META_VALIDATION_AND_POSITIVE_NEGATIVE_COMPETENCY_FIXTURES; no collection state read'}
        raise ValueError('SCHEMA_ACCEPTED_FORGED_AUTHORITY')
    graph = build(importer)
    report = validate_graph(graph)
    expected = {r['full_name']: importer.state(r)['components']['source']['commit'] for r in importer.inventory['repos']
                if importer.state(r)['components'].get('source', {}).get('status') == 'VERIFIED'}
    actual = {r['name']: r['commit'] for r in query(graph, 'provenance')}
    if actual != expected:
        raise ValueError('PROVENANCE_COMPETENCY_QUERY_MISMATCH')
    expected_refs = set()
    for repo in importer.inventory['repos']:
        h = importer.state(repo)['components'].get('history', {})
        if h.get('status') == 'VERIFIED':
            expected_refs.update((repo['full_name'], ref, sha) for ref, sha in read(h['manifest'])['refs'].items())
    actual_refs = {(r['name'], r['refName'], r['objectId']) for r in query(graph, 'history')}
    if actual_refs != expected_refs:
        raise ValueError('HISTORY_COMPETENCY_QUERY_MISMATCH')
    path = importer.root / 'acquisition.ttl'
    if action == 'export':
        temporary = path.with_suffix('.writing')
        payload = graph.serialize(format='turtle', encoding='utf-8')
        if len(payload) > 16 * 1024 * 1024:
            raise ValueError('GRAPH_EXPORT_BYTE_LIMIT')
        temporary.write_bytes(payload)
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
        report['path'] = str(path)
    elif action == 'check':
        if not path.exists():
            raise ValueError('GRAPH_NOT_EXPORTED')
        stored = Graph().parse(str(path), format='turtle')
        validate_graph(stored)
        if not isomorphic(graph, stored):
            raise ValueError('GRAPH_STALE_OR_MODIFIED')
        report['export_matches_current_state'] = True
    else:
        return query(graph, question)
    report['verified_source_repositories'] = len(actual)
    report['verified_git_repositories'] = len({name for name, ref, sha in expected_refs})
    report['git_references'] = len(expected_refs)
    report['live_KG_publication'] = False
    report['ok'] = True
    return report
