import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from scripts import hoh_entry as entry


class EntryTests(unittest.TestCase):
    def setUp(self):
        self.at = '2026-12-06T10:00:00Z'
        self.row = {'id':'1'*64, 'current':True, 'lastSeenAt':self.at, 'expiresAt':'2026-12-07T10:00:00Z'}
        self.source = {'source':entry.ENDPOINT, 'observedAt':self.at, 'sessions':[self.row]}

    def view(self, at=None):
        return entry.project(self.source, now=entry.instant(at or self.at))['@graph']

    def test_refresh_preserves_identity_and_separate_sessions_stay_separate(self):
        first = self.view()[0]['member'][0]
        self.source['sessions'].append({**self.row, 'id':'2'*64, 'current':False, 'lastSeenAt':None})
        self.source['sessions'].reverse()
        self.source['observedAt'] = '2026-12-06T10:00:10Z'
        graph = self.view(self.source['observedAt'])
        self.assertEqual(len(set(graph[0]['member'])), 2)
        self.assertIn(first, graph[0]['member'])
        self.assertNotIn(self.row['id'], json.dumps(graph))
        self.assertEqual([n['about'] for n in graph if n.get('current')], [first])
        self.assertEqual(graph[0]['scope'], 'e:unverified-replay')

    def test_revocation_expiry_and_stale_snapshot(self):
        self.row['expiresAt'] = '2026-12-06T10:00:30Z'
        self.assertEqual(len(self.view('2026-12-06T10:00:29Z')[0]['member']), 1)
        self.assertEqual(self.view('2026-12-06T10:00:30Z')[0]['member'], [])
        self.row['expiresAt'] = '2026-12-07T10:00:00Z'
        self.assertEqual(len(self.view('2026-12-06T10:00:59Z')[0]['member']), 1)
        stale = self.view('2026-12-06T10:01:00Z')
        self.assertEqual((stale[0]['state'], len(stale)), ('e:stale', 1))
        self.source['sessions'] = []
        self.assertEqual(self.view()[0]['member'], [])
        self.assertEqual(self.view()[0]['state'], 'e:fresh')

    def test_invalid_scope_schema_clock_and_duplicates(self):
        other = '2'*64
        for patch in ({'source':'https://elsewhere.invalid'}, {'sessions':[self.row, self.row]},
                      {'sessions':[self.row, {**self.row, 'id':other}]},
                      {'sessions':[{**self.row, 'current':'true'}]}, {'csrfToken':'sensitive'},
                      {'sessions':[{**self.row, 'principalId':'private'}]},
                      {'observedAt':'2026-12-06T10:00:01Z'}, {'observedAt':'not a timestamp'}):
            with self.subTest(fields=list(patch)), self.assertRaises(ValueError):
                entry.project({**self.source, **patch}, now=entry.instant(self.at))

    def test_cli_questions_read_stdin_in_the_graph_environment(self):
        raw = copy.deepcopy(self.source)
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        raw['observedAt'] = raw['sessions'][0]['lastSeenAt'] = entry.stamp(now)
        raw['sessions'][0]['expiresAt'] = entry.stamp(now+timedelta(days=1))
        result = subprocess.run([os.sys.executable, str(entry.ROOT/'cli.py'), 'hoh',
                                 'query', 'current-browser'], input=json.dumps(raw),
                                text=True, capture_output=True, check=True, timeout=15)
        self.assertEqual(len(json.loads(result.stdout)['answers']), 1)

    def test_unsafe_cookie_jar_fails_before_network(self):
        with tempfile.TemporaryDirectory() as temp:
            jar = Path(temp)/'cookies'
            jar.write_text('')
            jar.chmod(0o644)
            with self.assertRaisesRegex(ValueError, 'private'):
                entry.read_live(jar)


@unittest.skipUnless(os.getenv('OMC_HOH_LIVE_ENTRY') == '1', 'opt-in public HOH guest canary')
class PublicEntryTests(unittest.TestCase):
    def test_ordinary_visit_refresh_and_logout(self):
        origin = 'https://metahumotonic.com'
        with tempfile.TemporaryDirectory() as temp:
            jar = Path(temp).resolve()/'guest.cookies'
            jar.touch(mode=0o600)
            def call(path, post=False, csrf=''):
                cmd = ['curl','-q','-sS','--proto','=https','--max-time','10','--max-filesize',str(entry.LIMIT),
                       '--cookie',str(jar),'--cookie-jar',str(jar),'-H','Origin: '+origin,
                       '-H','Accept: application/json','--write-out','\\n%{http_code}']
                if post:
                    cmd.extend(['-H','Content-Type: application/json','--data','{}'])
                if csrf:
                    cmd.extend(['-H','@-'])
                reply = subprocess.run([*cmd, origin+'/api/program-feed/v1'+path],
                    input=('X-CSRF-Token: '+csrf+'\n').encode() if csrf else b'', capture_output=True,
                    timeout=12, check=True).stdout
                body, _, status = reply.rpartition(b'\n')
                return int(status), json.loads(body)

            status, session = call('/session', post=True)
            self.assertEqual(status, 200)
            csrf = session['csrfToken']
            try:
                initial = entry.read_live(jar)
                self.assertTrue([r['id'] for r in initial['sessions'] if r['current']] == [session['sessionId']])
                first = entry.project(initial, live=True)['@graph'][0]
                self.assertEqual(len(first['member']), 1)
                status, refreshed = call('/session', post=True)
                self.assertEqual(status, 200)
                csrf = refreshed['csrfToken']
                second = entry.project(entry.read_live(jar), live=True)['@graph'][0]
                self.assertEqual(first['member'], second['member'])
            finally:
                status, _ = call('/auth/logout', post=True, csrf=csrf)
                self.assertEqual(status, 200)
            with self.assertRaisesRegex(ValueError, 'HTTP 401'):
                entry.read_live(jar)
