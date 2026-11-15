#!/usr/bin/env python3
"""Verify an OMC network projection against the pinned CHU_OS v0.1 reference model.

This is a read-only compatibility verifier.  It neither submits the projection
to CHU_OS nor changes HSWM or an OMC placement.
"""
import argparse
import base64
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys

try:
    from .placement import atomic, load
except ImportError:
    from placement import atomic, load


SCHEMA = 'omc-network-chu/1'
REPORT_SCHEMA = 'omc-network-chu-native-verification/1'
CID_RE = re.compile(r'^urn:sha256:[0-9a-f]{64}$')
HEX_RE = re.compile(r'^[0-9a-f]{64}$')
HEAD_RE = re.compile(r'^[0-9a-f]{40}$')
REQUIRED_FILES = (
    'scripts/chu_model.py',
    'spec/DATA_MODEL.md',
    'spec/IDENTITY.md',
    'spec/OPERATIONS.md',
    'spec/PROJECTION.md',
    'spec/ontology.ttl',
    'spec/shapes.ttl',
)


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _cid(data):
    return 'urn:sha256:' + hashlib.sha256(data).hexdigest()


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
                      allow_nan=False).encode('utf-8')


def _direct_root(value):
    root = Path(value)
    _require(root.is_absolute(), 'CHU_OS root must be an absolute path')
    _require(root.exists() and root.is_dir() and not root.is_symlink(),
             'CHU_OS root must be a direct existing directory')
    _require(root.resolve() == root, 'CHU_OS root must be canonical')
    return root


def _source_pins(reference, root):
    _require(isinstance(reference, dict) and reference.get('owner') == 'CHU_OS',
             'Expected CHU_OS reference owner')
    _require(isinstance(reference.get('head'), str) and HEAD_RE.fullmatch(reference['head']),
             'Expected pinned 40-character CHU_OS head')
    files = reference.get('files')
    _require(isinstance(files, dict) and set(files) == set(REQUIRED_FILES),
             'Reference must pin exactly the CHU_OS v0.1 contract files')
    observed = {}
    for relative in REQUIRED_FILES:
        expected = files[relative]
        _require(isinstance(expected, str) and HEX_RE.fullmatch(expected),
                 'Invalid source pin for ' + relative)
        path = root / relative
        _require(path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(root),
                 'Pinned source missing or unsafe: ' + relative)
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        _require(actual == expected, 'Pinned CHU_OS source changed: ' + relative)
        observed[relative] = actual
    return observed


def _objects(bundle):
    rows = bundle.get('objects')
    _require(isinstance(rows, list) and rows, 'objects must be a nonempty list')
    data = {}
    for row in rows:
        _require(isinstance(row, dict) and set(row) == {'cid', 'bytes_base64', 'byte_length'},
                 'Invalid network object record')
        cid, encoded, length = row['cid'], row['bytes_base64'], row['byte_length']
        _require(isinstance(cid, str) and CID_RE.fullmatch(cid), 'Invalid object CID')
        _require(isinstance(encoded, str) and isinstance(length, str) and re.fullmatch(r'0|[1-9][0-9]*', length),
                 'Network object requires Base64 and decimal byte_length')
        try:
            raw = base64.b64decode(encoded, validate=True)
        except Exception as error:
            raise ValueError('Invalid object Base64') from error
        _require(int(length) == len(raw) and _cid(raw) == cid, 'Object CID or byte length mismatch')
        _require(cid not in data, 'Duplicate object CID')
        data[cid] = raw
    return data


def _edges(bundle, objects):
    rows = bundle.get('edges')
    _require(isinstance(rows, list) and rows, 'edges must be a nonempty list')
    output = []
    ids = set()
    for row in rows:
        _require(isinstance(row, dict) and set(row) == {'cid', 'record'}, 'Invalid edge row')
        edge_id, record = row['cid'], row['record']
        _require(isinstance(edge_id, str) and CID_RE.fullmatch(edge_id) and edge_id not in ids,
                 'Invalid or duplicate edge CID')
        _require(isinstance(record, dict) and set(record) == {'schema', 'type', 'participants'} and
                 record.get('schema') == 'chu-edge/v1' and record.get('type') == 'group',
                 'Only native chu-edge/v1 group records are accepted')
        participants = record.get('participants')
        _require(isinstance(participants, list) and len(participants) >= 2,
                 'A group edge needs a group and one or more members')
        for index, participant in enumerate(participants):
            _require(isinstance(participant, dict) and set(participant) == {'role', 'node'} and
                     participant.get('role') == ('group' if index == 0 else 'member') and
                     isinstance(participant.get('node'), str) and participant['node'] in objects,
                     'Invalid native group role or dangling endpoint')
        _require(_cid(_canonical(record)) == edge_id, 'Edge CID does not match exact CHU encoding')
        ids.add(edge_id)
        output.append((edge_id, record))
    return output


def validate_bundle(bundle, chu_root):
    """Validate the portable bundle before importing optional CHU_OS dependencies."""
    _require(isinstance(bundle, dict) and bundle.get('schema') == SCHEMA, 'Unknown network CHU schema')
    root = _direct_root(chu_root)
    observed_pins = _source_pins(bundle.get('reference'), root)
    objects = _objects(bundle)
    edges = _edges(bundle, objects)
    state = bundle.get('state')
    _require(isinstance(state, dict) and set(state) == {'schema', 'nodes', 'edges'} and
             state['schema'] == 'chu-state/v1', 'Invalid CHU state record')
    _require(state['nodes'] == sorted(objects) and state['edges'] == sorted(edge_id for edge_id, _ in edges),
             'State must contain exactly sorted object and edge CIDs')
    _require(_cid(_canonical(state)) == bundle.get('identity', {}).get('snapshot_cid'),
             'Snapshot CID does not match exact CHU state encoding')
    identity = bundle.get('identity')
    _require(isinstance(identity, dict) and set(identity) == {'network_uid', 'root_cid', 'snapshot_cid'} and
             isinstance(identity['network_uid'], str) and identity['network_uid'] and
             identity['root_cid'] in objects and identity['snapshot_cid'] == _cid(_canonical(state)),
             'Invalid network identity')
    return {'root': root, 'pins': observed_pins, 'objects': objects, 'edges': edges,
            'state': state, 'identity': identity}


def _load_native(root):
    path = root / 'scripts/chu_model.py'
    name = '_omc_chu_model_' + hashlib.sha256(str(path).encode()).hexdigest()
    spec = importlib.util.spec_from_file_location(name, path)
    _require(spec is not None and spec.loader is not None, 'Unable to load pinned CHU_OS model')
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(name, None)
        raise
    return module


def _validate_omc_projection(bundle):
    """Use the owner projection validator before treating bytes as a CHU input."""
    try:
        from .network_chu import validate
    except ImportError:
        from network_chu import validate
    validate(bundle)


def verify(bundle, chu_root):
    """Run one bounded, local reference-model compatibility verification."""
    # Native CHU shape checks only know group/member.  This owner check binds
    # those bytes back to OMC's network entities, TTL gates and UNKNOWN-only
    # admission boundary before optional native dependencies are imported.
    _validate_omc_projection(bundle)
    checked = validate_bundle(bundle, chu_root)
    native = _load_native(checked['root'])
    model = native.Model()
    create = native.Change('create', add_nodes=tuple(checked['objects'].values()))
    create_id = 'omc-network-chu:create:' + checked['identity']['snapshot_cid'][-16:]
    # The reference profile itself is attributed to this fixed reference actor.
    # Reuse it so the owner's own RDF shape has the required SoftwareAgent node.
    actor = 'urn:chu:agent:reference'
    created = model.apply(model.initial, create, create_id, actor=actor)
    native_edges = tuple(native.Edge(record['type'], tuple(native.Incidence(part['role'], part['node'])
                                                       for part in record['participants']))
                         for _, record in checked['edges'])
    link = native.Change('link', add_edges=native_edges)
    link_id = 'omc-network-chu:link:' + checked['identity']['snapshot_cid'][-16:]
    result = model.apply(created, link, link_id, actor=actor)
    replay = model.apply(created, link, link_id, actor=actor)
    _require(result == replay and result == checked['identity']['snapshot_cid'],
             'Native request replay or snapshot identity mismatch')
    actual = model.states[result]
    _require(dict(actual.nodes) == checked['objects'], 'Native node bytes differ from supplied objects')
    _require(tuple(sorted(edge.cid for edge in actual.edges)) == tuple(checked['state']['edges']),
             'Native edge state differs from supplied state')
    expected_records = dict(checked['edges'])
    _require({edge.cid: edge.record() for edge in actual.edges} == expected_records,
             'Native ordered roles differ from supplied group edges')
    info = {'sources': {}}
    graph = native.to_rdf(model, info)
    initial_validation = native.validate_rdf(graph)
    _require(initial_validation.get('ok') is True, 'Native RDF/SHACL validation failed')
    roundtrip = native.Graph().parse(data=graph.serialize(format='nt'), format='nt')
    _require(set(graph) == set(roundtrip), 'Native RDF roundtrip changed graph content')
    roundtrip_validation = native.validate_rdf(roundtrip)
    _require(roundtrip_validation.get('ok') is True, 'Native RDF roundtrip validation failed')
    rows = list(roundtrip.query('''
        PREFIX chu: <https://github.com/gj3447/CHU/vocab#>
        SELECT ?edge ?role ?ordinal ?node WHERE {
          VALUES ?state { <%s> }
          ?state chu:containsEdge ?edge .
          ?edge chu:hasIncidence ?incidence .
          ?incidence chu:role ?role ; chu:ordinal ?ordinal ; chu:node ?node .
        } ORDER BY ?edge ?ordinal
    ''' % result))
    actual_rows = [(str(edge), str(role), int(ordinal), str(node))
                   for edge, role, ordinal, node in rows]
    expected_rows = sorted((edge_id, part['role'], ordinal, part['node'])
                           for edge_id, record in checked['edges']
                           for ordinal, part in enumerate(record['participants']))
    _require(actual_rows == expected_rows,
             'Explicit snapshot role/endpoint query differs from supplied incidences')
    return {
        'schema': REPORT_SCHEMA,
        'status': 'REFERENCE_MODEL_ACCEPTED',
        'admission': 'NOT_SUBMITTED',
        'runtime': 'NOT_READY',
        'hswm': 'NOT_CONNECTED',
        'network_uid': checked['identity']['network_uid'],
        'root_cid': checked['identity']['root_cid'],
        'snapshot_cid': result,
        'object_count': len(checked['objects']),
        'edge_count': len(checked['edges']),
        'incidence_count': len(actual_rows),
        'source_pins': checked['pins'],
        'native': {
            'model': 'scripts/chu_model.py',
            'create_result_cid': created,
            'idempotent_link_replay': True,
            'prior_snapshot_retained': created in model.states,
            'rdf_shacl': 'PASS',
            'rdf_roundtrip': 'PASS',
            'snapshot_scoped_role_endpoint_query': 'PASS',
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle', required=True, help='omc-network-chu/1 JSON bundle')
    parser.add_argument('--chu-root', required=True, help='absolute, direct CHU_OS checkout')
    parser.add_argument('--out', help='write report to a new or replaceable caller-selected path')
    args = parser.parse_args(argv)
    bundle = load(args.bundle)
    report = verify(bundle, args.chu_root)
    if args.out:
        atomic(args.out, report)
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
