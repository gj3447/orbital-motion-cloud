"""Read-through OMC membership from HOH's normal authenticated session list."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

if __package__:
    from .resource_judgment import verdict
else:
    from resource_judgment import verdict

ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / 'graph/hoh-entry.jsonld'
ENDPOINT = 'https://metahumotonic.com/api/program-feed/v1/auth/sessions'
LIMIT = 2 * 1024**2


def require(condition, message):
    if not condition:
        raise ValueError(message)


def instant(value):
    require(isinstance(value, str) and len(value) <= 40, 'Expected an ISO timestamp')
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        raise ValueError('Invalid ISO timestamp') from None
    require(parsed.tzinfo is not None, 'Timestamp needs a timezone')
    return parsed.astimezone(timezone.utc)


def stamp(value):
    return value.isoformat().replace('+00:00', 'Z')


def digest(value):
    raw = json.dumps(value, separators=(',', ':'), sort_keys=True).encode()
    return hashlib.sha256(raw).hexdigest()


def model():
    data = json.loads(MODEL.read_bytes())
    entries = {node['@id']: node for node in data['@graph']}
    rule = entries['e:ordinary-use']
    require(entries['e:hoh-session-source']['path'] == ENDPOINT and
            rule['grantsNativeDispatch'] is False and rule['startsBrowserWork'] is False and
            rule['autoRole'] == 'e:browser-session', 'Unsupported HOH entry contract')
    return data, rule


def project(envelope, *, now=None, live=False):
    data, rule = model()
    require(isinstance(envelope, dict) and set(envelope) == {'source', 'observedAt', 'sessions'} and
            envelope['source'] == ENDPOINT, 'Expected the scoped HOH session-list envelope')
    observed = instant(envelope['observedAt'])
    now = datetime.now(timezone.utc) if now is None else now
    age = (now - observed).total_seconds()
    require(age >= 0, 'Future observation')
    rows = envelope['sessions']
    require(isinstance(rows, list) and len(rows) <= 10000, 'Invalid HOH session list')
    sessions = {}
    for row in rows:
        require(isinstance(row, dict) and set(row) == {'id','current','expiresAt','lastSeenAt'},
                'Unexpected HOH session-list fields')
        key = row['id']
        require(isinstance(key, str) and re.fullmatch('[a-f0-9]{64}', key) and
                key not in sessions and type(row['current']) is bool, 'Invalid or duplicate session')
        expires = instant(row['expiresAt'])
        seen = instant(row['lastSeenAt']) if row['lastSeenAt'] is not None else None
        require(seen is None or (seen <= observed and seen <= expires), 'Invalid last observation time')
        sessions[key] = (expires, seen, row['current'])
    require(sum(current for _, _, current in sessions.values()) <= 1, 'Multiple current sessions')
    fresh = age < rule['ttlSeconds']
    scope = 'e:authenticated-read' if live else 'e:unverified-replay'
    snapshot_id = 'e:snapshot:' + digest([scope, stamp(observed), stamp(now), sorted(rows, key=lambda r:r['id'])])
    snapshot = {'@id':snapshot_id, '@type':'e:Snapshot', 'rule':rule['@id'], 'source':'e:hoh-session-source',
                'scope':scope, 'observedAt':stamp(observed), 'asOf':stamp(now),
                'state':'e:fresh' if fresh else 'e:stale', 'member':[], 'evidence':[]}
    graph = [snapshot]
    for key, (expires, seen, current) in sorted(sessions.items()):
        if verdict('hoh', {'fresh': fresh, 'unexpired': expires > now}) != 'INCLUDE_SESSION':
            continue
        # The public HOH session ID is scoped to the issuing installation. Never
        # reuse a credential, account identity, fingerprint or native host UID.
        node_id = 'e:browser:' + digest([ENDPOINT, key])
        witness_id = 'e:use:' + digest([snapshot_id, node_id])
        snapshot['member'].append(node_id)
        snapshot['evidence'].append(witness_id)
        graph.append({'@id':node_id, '@type':'e:BrowserSessionNode', 'appliesRole':rule['autoRole']})
        graph.append({'@id':witness_id, '@type':'e:SessionEvidence', 'about':node_id,
                      'source':'e:hoh-session-source', 'expiresAt':stamp(expires), 'current':current,
                      **({'lastSeenAt':stamp(seen)} if seen else {})})
    return {'@context':data['@context'], '@graph':graph}


def read_live(jar):
    # curl scopes Netscape cookie files to their registered domain and path.
    path = Path(jar).absolute()
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077 and
            path.resolve() == path and '=' not in str(path), 'Use a private owner-only cookie jar')
    result = subprocess.run(['curl', '-q', '--silent', '--fail', '--proto', '=https',
                             '--max-time', '10', '--max-filesize', str(LIMIT),
                             '--cookie', str(path), '--header', 'Accept: application/json',
                             '--write-out', '\\n%{http_code}', ENDPOINT], capture_output=True, timeout=12)
    body, _, status = result.stdout.rpartition(b'\n')
    require(result.returncode == 0 and status == b'200' and len(body) <= LIMIT,
            'HOH session list unavailable (HTTP ' + status.decode('ascii', 'replace')[:3] + ')')
    return {'source': ENDPOINT, 'observedAt': stamp(datetime.now(timezone.utc)), 'sessions': json.loads(body)}


def add_commands(parser):
    sub = parser.add_subparsers(dest='graph_action', required=True)
    sub.add_parser('policy', help='Show the versioned RDF entry contract')
    sub.add_parser('check', help='Check SHACL shapes, source pins and competency questions')
    replay = sub.add_parser('project', help='Read an owner session-list envelope on stdin')
    replay.add_argument('--as-of', help='Explicit historical evaluation timestamp')
    sub.add_parser('live', help='Read the current principal via the existing HOH API').add_argument('--cookie-jar', required=True)
    from .hoh_entry_check import QUESTIONS
    ask = sub.add_parser('query', help='Run a stored SPARQL question; current-browser reads an envelope on stdin')
    ask.add_argument('name', choices=QUESTIONS)


def execute(args):
    from .hoh_entry_check import query, check, dependencies
    try:
        if args.graph_action == 'check':
            value = check()
        elif args.graph_action == 'policy':
            value, _ = model()
        elif args.graph_action == 'live':
            value = project(read_live(args.cookie_jar), live=True)
        elif args.graph_action == 'query':
            dependencies()  # Select the graph interpreter before consuming stdin.
            parts = [model()[0]]
            if args.name == 'current-browser':
                parts.append(project(read_envelope()))
            value = {'question':args.name, 'answers':query(parts, args.name)}
            if args.name == 'current-browser':
                snapshot = parts[1]['@graph'][0]
                value['snapshot'] = {key:snapshot[key] for key in ('state','scope','observedAt','asOf')}
        else:
            value = project(read_envelope(), now=instant(args.as_of) if args.as_of else None)
        print(json.dumps(value, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(json.dumps({'status':'UNAVAILABLE', 'reason':str(error)[:200]}))
        return 2


def read_envelope():
    raw = sys.stdin.buffer.read(LIMIT+1)
    require(len(raw) <= LIMIT, 'Input too large')
    return json.loads(raw)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    add_commands(parser)
    return execute(parser.parse_args(argv))
