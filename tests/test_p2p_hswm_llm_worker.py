import hashlib
import json
import subprocess
import unittest
from unittest.mock import patch
from scripts import p2p_hswm_llm_worker as worker


class WorkerTests(unittest.TestCase):
    def request(self,action):
        raw=worker.encode([{'uid':'one','type':'FINDING'},{'uid':'two','type':'SOURCE'}])
        source={'ruleUid':'rule:native-view','revision':'1','sha256':hashlib.sha256(raw).hexdigest(),'bytes':len(raw),'text':raw.decode()}
        payload={'task':'{"uid":"one"}','coalition':{'uid':action},'sources':[source]}
        return {'schema':'hswm-w-request/v1','requestSha256':hashlib.sha256(worker.encode(payload)).hexdigest(),'payload':payload}

    def test_actual_model_prompt_has_exact_selected_context_and_reports_usage(self):
        reply={'choices':[{'message':{'content':'[ "FINDING", null, null, null ]'}}],'usage':{'total_tokens':123}}
        for action in ('action:full','action:selected'):
            with patch.object(worker.subprocess,'run',return_value=subprocess.CompletedProcess([],0,worker.encode(reply),b'')) as call:
                result=worker.run(self.request(action),['ssh','host'],'fixed-model')
            prompt=json.loads(call.call_args.kwargs['input'])['messages'][0]['content']
            self.assertIn('/usr/bin/curl', call.call_args.args[0][-1])
            self.assertNotIn('python', call.call_args.args[0][-1])
            self.assertIn('--data-binary @-', call.call_args.args[0][-1])
            self.assertEqual('"uid":"two"' in prompt,action=='action:full')
            self.assertEqual(result['tokens'],123)
            self.assertEqual(result['response']['answer'],'["FINDING",null,null,null]')

    def test_missing_usage_and_malformed_model_answer_are_not_success(self):
        reply={'choices':[{'message':{'content':'I do not know'}}]}
        with patch.object(worker.subprocess,'run',return_value=subprocess.CompletedProcess([],0,worker.encode(reply),b'')):
            result=worker.run(self.request('action:full'),['ssh','host'],'fixed-model')
        self.assertIsNone(result['tokens'])
        self.assertEqual(result['response']['answer'],'I do not know')

    def test_source_or_request_changes_prevent_model_calls(self):
        request=self.request('action:full');request['payload']['sources'][0]['text']='changed'
        with patch.object(worker.subprocess,'run') as call, self.assertRaises(AssertionError):
            worker.run(request,['ssh','host'],'fixed-model')
        call.assert_not_called()

    def test_project_text_fields_never_enter_model_prompt(self):
        request = self.request('action:full')
        rows = [{'uid': 'one', 'type': 'FINDING', 'source_text': 'private implementation', 'build_context': 'private build'}]
        raw = worker.encode(rows); source = request['payload']['sources'][0]
        source.update(text=raw.decode(), bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
        request['requestSha256'] = hashlib.sha256(worker.encode(request['payload'])).hexdigest()
        reply = {'choices': [{'message': {'content': '["FINDING",null,null,null]'}}]}
        with patch.object(worker.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, worker.encode(reply), b'')) as call:
            worker.run(request, ['ssh', 'host'], 'fixed-model')
        self.assertNotIn(b'private', call.call_args.kwargs['input'])

    def test_transport_failure_is_not_retried_or_given_zero_cost(self):
        with patch.object(worker.subprocess,'run',side_effect=subprocess.TimeoutExpired('ssh',60)) as call:
            with self.assertRaises(subprocess.TimeoutExpired):worker.run(self.request('action:full'),['ssh','host'],'fixed-model')
        self.assertEqual(call.call_count,1)

if __name__=='__main__':unittest.main()
