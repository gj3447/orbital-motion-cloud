import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from scripts import rebalance_corpus as corpus
from scripts.placement import Refused, digest


class CorpusTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / 'user.txt').write_bytes('원문\r\n'.encode())
        (self.root / 'ai.txt').write_bytes(b'interpretation\n')
        self.context = {'usl_graph': {'schema': 'usl-resource-graph/v1', 'resources': []},
                        'hswm_read_set': {'status': 'NOT_CONNECTED'}}

    def tearDown(self):
        self.temp.cleanup()

    def test_distinct_source_bytes_and_context_survive_corpus_creation(self):
        bundle = corpus.prepare(self.root, ['user.txt', 'ai.txt'], self.context, self.root / 'corpus.jsonl')
        rows = [json.loads(line) for line in (self.root / 'corpus.jsonl').read_bytes().splitlines()]
        self.assertEqual(rows[1]['text'].encode(), (self.root / 'user.txt').read_bytes())
        self.assertEqual(rows[1]['sha256'], hashlib.sha256((self.root / 'user.txt').read_bytes()).hexdigest())
        self.assertEqual(bundle['expected_result']['documents_verified'], 2)
        self.assertEqual(bundle['expected_result']['characters'], sum(len(r['text']) for r in rows))
        self.assertEqual(bundle['semantic_context'], self.context)
        self.assertEqual(bundle['semantic_context_digest'], digest(self.context))
        bundle['semantic_context']['hswm_read_set']['status'] = 'edited copy'
        self.assertEqual(self.context['hswm_read_set']['status'], 'NOT_CONNECTED')

    def test_duplicate_escape_symlink_and_binary_sources_are_rejected(self):
        (self.root / 'link.txt').symlink_to(self.root / 'user.txt')
        (self.root / 'binary.txt').write_bytes(b'\xff')
        for sources in (['user.txt', 'user.txt'], ['../escape'], ['link.txt'], ['binary.txt']):
            with self.subTest(sources=sources), self.assertRaises(Refused):
                corpus.build(self.root, sources)

    def test_existing_different_corpus_is_not_overwritten(self):
        out = self.root / 'corpus.jsonl'
        corpus.prepare(self.root, ['user.txt'], self.context, out)
        original = out.read_bytes()
        with self.assertRaisesRegex(Refused, 'collision'):
            corpus.prepare(self.root, ['ai.txt'], self.context, out)
        self.assertEqual(out.read_bytes(), original)

    def test_aggregate_budget_is_enforced(self):
        (self.root / 'large.txt').write_bytes(b'a' * (corpus.MAX_BYTES + 1))
        with self.assertRaises(Refused):
            corpus.build(self.root, ['large.txt'])


if __name__ == '__main__':
    unittest.main()
