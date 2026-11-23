import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from contextlib import contextmanager
from urllib.error import HTTPError
from urllib.request import Request, urlopen

spec = importlib.util.spec_from_file_location('browser_contribution', Path(__file__).parents[1] / 'scripts/browser_contribution.py')
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)


class Ledger:
    def __init__(self):
        self.db = sqlite3.connect(':memory:', isolation_level=None, check_same_thread=False)

    @contextmanager
    def transaction(self):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield self.db
            self.db.execute('COMMIT')
        except BaseException:
            self.db.execute('ROLLBACK')
            raise

    def close(self):
        self.db.close()


class Broker(Ledger):
    def __init__(self, *, root):
        super().__init__()
        self.root = root


class BrowserTests(unittest.TestCase):
    def setUp(self):
        self.time = 100
        self.ledger = Ledger()
        self.doc = {'id': 'test', 'title': '공개 문서', 'text': '한글 😀\nabc', 'publicationScope': 'PUBLIC_SHIPPABLE'}
        self.corpus = {'schema': 'omc-public-browser-corpus/1', 'documents': [self.doc]}
        self.service = api.BrowserContribution(self.ledger, self.corpus, lambda: self.time)
        self.p = 'a' * 64
        self.addCleanup(self.ledger.close)

    def join(self, principal=None):
        return self.service.call('join', principal or self.p, {'policy': api.POLICY, 'accepted': True})

    def test_no_consent_no_work_and_wrong_policy(self):
        for action, body in [('next', {}), ('join', {'policy': 'old', 'accepted': True}), ('join', {'policy': api.POLICY, 'accepted': False})]:
            with self.assertRaises(ValueError): self.service.call(action, self.p, body)
        self.assertEqual(self.ledger.db.execute('SELECT count(*) FROM browser_audits').fetchone()[0], 0)

    def test_exact_result_replay_and_idle_preserve_receipt(self):
        self.join()
        task = self.service.call('next', self.p, {})['task']
        self.assertEqual(task, self.service.call('next', self.p, {})['task'])
        body = {'jobId': task['jobId'], 'result': api.audit(self.doc['text']), 'elapsedMs': 0.3}
        first_time = int(self.time * 1000)
        for _ in range(2):
            result = self.service.call('result', self.p, body)
            self.assertEqual(result['verifiedAt'], first_time)
            self.time += 1
            self.assertEqual(result['accepted'], 1)
            self.assertEqual(result['resultAuthority'], 'OWNER_VERIFIED')
        self.time += 11
        self.assertIsNone(self.service.call('next', self.p, {})['task'])
        reopened = api.BrowserContribution(self.ledger, self.corpus, lambda: self.time)
        self.assertEqual(reopened.call('status', self.p, {})['accepted'], 1)

    def test_foreign_forged_and_cancelled_results_rejected(self):
        self.join(); self.join('b' * 64)
        task = self.service.call('next', self.p, {})['task']
        body = {'jobId': task['jobId'], 'result': api.audit(self.doc['text']), 'elapsedMs': 1}
        with self.assertRaises(ValueError): self.service.call('result', 'b' * 64, body)
        with self.assertRaises(ValueError): self.service.call('result', self.p, {**body, 'result': {'sha256': '0' * 64}})
        stopped = self.service.call('stop', self.p, {'workerTerminated': True})
        self.assertFalse(stopped['active'])
        self.join()
        with self.assertRaises(ValueError): self.service.call('result', self.p, body)
        row = json.loads(self.ledger.db.execute('SELECT payload FROM browser_audits').fetchone()[0])
        self.assertEqual(row['state'], 'CANCELLED')
        self.assertEqual(row['remoteTermination'], 'BROWSER_REPORTED')

    def test_expired_assignment_does_not_claim_remote_termination(self):
        self.join(); self.service.call('next', self.p, {})
        self.time += 46
        result = self.service.call('status', self.p, {})
        self.assertFalse(result['active'])
        row = json.loads(self.ledger.db.execute('SELECT payload FROM browser_audits').fetchone()[0])
        self.assertEqual(row['state'], 'EXPIRED')
        self.assertEqual(row['remoteTermination'], 'UNKNOWN')

    def test_replication_is_bounded_and_revision_changes_create_new_work(self):
        for principal in [self.p, 'b' * 64]:
            self.join(principal)
            self.assertIsNotNone(self.service.call('next', principal, {})['task'])
        self.join('c' * 64)
        self.assertIsNone(self.service.call('next', 'c' * 64, {})['task'])
        changed = {**self.corpus, 'documents': [{**self.doc, 'text': 'new revision'}]}
        new = api.BrowserContribution(self.ledger, changed, lambda: self.time)
        self.assertIsNotNone(new.call('next', 'c' * 64, {})['task'])

    def test_boolean_is_not_an_integer_audit_count(self):
        corpus = {**self.corpus, 'documents': [{**self.doc, 'text': 'one'}]}
        service = api.BrowserContribution(self.ledger, corpus, lambda: self.time)
        service.call('join', self.p, {'policy': api.POLICY, 'accepted': True})
        task = service.call('next', self.p, {})['task']
        with self.assertRaises(ValueError):
            service.call('result', self.p, {'jobId': task['jobId'], 'elapsedMs': 1,
                'result': {**api.audit('one'), 'lines': True}})

    def test_replayed_receipt_cannot_hide_outstanding_work(self):
        corpus = {**self.corpus, 'documents': [self.doc, {**self.doc, 'id': 'second', 'text': 'second document'}]}
        service = api.BrowserContribution(self.ledger, corpus, lambda: self.time)
        service.call('join', self.p, {'policy': api.POLICY, 'accepted': True})
        first = service.call('next', self.p, {})['task']
        body = {'jobId': first['jobId'], 'result': api.audit(first['text']), 'elapsedMs': 1}
        self.assertEqual(service.call('result', self.p, body)['state'], 'AVAILABLE')
        self.time += 11
        self.assertIsNotNone(service.call('next', self.p, {})['task'])
        self.assertEqual(service.call('result', self.p, body)['state'], 'WORK_ASSIGNED')
        self.assertEqual(service.call('status', self.p, {})['state'], 'WORK_ASSIGNED')

    def test_cancellation_cooldown_is_not_an_empty_queue(self):
        self.join(); self.service.call('next', self.p, {})
        self.service.call('stop', self.p, {})
        self.join()
        self.assertEqual(self.service.call('next', self.p, {})['state'], 'COOLDOWN')
        self.time += 11
        self.assertIsNotNone(self.service.call('next', self.p, {})['task'])

    def test_private_oversize_and_executable_fields_rejected(self):
        for doc in [{**self.doc, 'publicationScope': 'PRIVATE'}, {**self.doc, 'text': 'x' * 65537}, {**self.doc, 'code': 'bad'}]:
            with self.assertRaises(ValueError): api.BrowserContribution(self.ledger, {**self.corpus, 'documents': [doc]})


class BrowserHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.owner = root / 'owner'
        self.owner.mkdir()
        token = root / 'token'
        token.write_text('f' * 64)
        token.chmod(0o600)
        corpus = root / 'corpus.json'
        self.document = {'id': 'public', 'title': '공개 합성 문서', 'text': 'public synthetic evidence',
                         'publicationScope': 'PUBLIC_SHIPPABLE'}
        corpus.write_text(json.dumps({'schema': 'omc-public-browser-corpus/1', 'documents': [self.document]}))
        config = root / 'config.json'
        config.write_text(json.dumps({'tokenFile': str(token), 'corpusFile': str(corpus), 'enabled': True}))
        self.server = api.build_server(self.owner, config, 0, Broker)
        self.addCleanup(self.server.browser_service.broker.close)
        self.addCleanup(self.server.server_close)

    def call(self, action, principal, body, expected=200):
        payload = json.dumps({'principal': principal, 'body': body}).encode()
        request = Request('http://127.0.0.1:%d/v1/browser/%s' % (self.server.server_port, action),
                          data=payload, headers={'Authorization': 'Bearer ' + 'f' * 64, 'Content-Type': 'application/json'})
        thread = threading.Thread(target=self.server.handle_request)
        thread.start()
        try:
            with urlopen(request, timeout=2) as response:
                self.assertEqual(response.status, expected)
                return json.loads(response.read())
        except HTTPError as error:
            self.assertEqual(error.code, expected)
            return json.loads(error.read())
        finally:
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())

    def test_http_owner_path_cancels_then_reassigns_public_audit(self):
        first, second = 'a' * 64, 'b' * 64
        self.assertTrue(self.call('join', first, {'policy': api.POLICY, 'accepted': True})['active'])
        task = self.call('next', first, {})['task']
        self.assertIsNotNone(task)
        stopped = self.call('stop', first, {'workerTerminated': True})
        self.assertEqual(stopped['state'], 'STOPPED')
        late = {'jobId': task['jobId'], 'result': api.audit(task['text']), 'elapsedMs': 1}
        self.assertEqual(self.call('result', first, late, expected=409)['error'], 'OMC_REQUEST_REJECTED')
        self.call('join', second, {'policy': api.POLICY, 'accepted': True})
        reassigned = self.call('next', second, {})['task']
        self.assertIsNotNone(reassigned)
        self.assertNotEqual(reassigned['jobId'], task['jobId'])
        accepted = self.call('result', second, {'jobId': reassigned['jobId'],
                                                 'result': api.audit(reassigned['text']), 'elapsedMs': 1})
        self.assertEqual((accepted['accepted'], accepted['resultAuthority']), (1, 'OWNER_VERIFIED'))


if __name__ == '__main__': unittest.main()
