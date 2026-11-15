#!/usr/bin/env python3
"""One bounded local-DGX model call for the fixed W producer lookup pilot.

The adapter acknowledges received source bytes, not model comprehension. The
model sees either the complete native content view or exactly one selected atom.
The remote executes the installed native curl HTTP client; Python stays on DW.
"""
import argparse
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import sys

HTTP_COMMAND = ['/usr/bin/curl', '--disable', '--noproxy', '*', '--proxy', '',
                '--proto', '=http', '--max-redirs', '0', '--connect-timeout', '2',
                '--max-time', '50', '--max-filesize', '262144', '--fail', '--silent', '--show-error',
                '--header', 'Content-Type: application/json', '--data-binary', '@-',
                'http://127.0.0.1:8000/v1/chat/completions']

def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()

def run(request, ssh, model):
    assert request['schema'] == 'hswm-w-request/v1'
    payload = request['payload']
    assert hashlib.sha256(encode(payload)).hexdigest() == request['requestSha256']
    sources = {}
    read = []
    for source in payload['sources']:
        raw = source['text'].encode()
        assert len(raw) == source['bytes'] and hashlib.sha256(raw).hexdigest() == source['sha256']
        sources[source['ruleUid']] = source['text']
        read.append(dict(ruleUid=source['ruleUid'], revision=source['revision'], sha256=source['sha256'], bytesRead=len(raw)))
    task = json.loads(payload['task'])
    rows = json.loads(sources['rule:native-view'])
    action = payload['coalition']['uid']
    assert action in ('action:full', 'action:selected')
    chosen = rows if action == 'action:full' else [n for n in rows if n['uid'] == task['uid']]
    # The pilot needs only these semantic fields, never source text/build data.
    context = [{k: row[k] for k in ('uid', 'type', 'status', 'authority', 'observedOutcome') if k in row}
               for row in chosen]
    assert context
    prompt = 'Use only these records. For the requested UID return a JSON array [type,status,authority,observedOutcome]. Use null for a missing field. No explanation.\nUID: ' + task['uid'] + '\nRecords:\n' + encode(context).decode()
    body = {'model': model, 'messages': [{'role': 'user', 'content': prompt}],
            'temperature': 0, 'max_tokens': 128, 'stream': False,
            'chat_template_kwargs': {'enable_thinking': False}}
    encoded_body = encode(body)
    assert len(encoded_body) <= 262144
    response = subprocess.run([*ssh, shlex.join(HTTP_COMMAND)], input=encoded_body,
                              capture_output=True, timeout=60, check=True)
    assert len(response.stdout) <= 262144
    result = json.loads(response.stdout)
    answer = result['choices'][0]['message']['content']
    assert isinstance(answer, str)
    answer = answer.strip()
    try:
        normalized = json.loads(answer)
        if isinstance(normalized, list) and len(normalized) == 4:
            answer = encode(normalized).decode()
    except ValueError:
        pass  # Preserve invalid model output as an independently judged failure.
    usage = result.get('usage', {})
    tokens = usage.get('total_tokens')
    if not isinstance(tokens, int) or tokens < 0:
        tokens = None
    return {'response': {'schema': 'hswm-w-response/v1', 'requestSha256': request['requestSha256'],
                         'read': read, 'answer': answer}, 'tokens': tokens}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--route', required=True, type=Path)
    parser.add_argument('--model', required=True)
    args = parser.parse_args()
    route = json.loads(args.route.read_text())
    assert route['argv'][0] == 'ssh'
    raw = sys.stdin.buffer.read(262145)
    assert len(raw) <= 262144
    print(json.dumps(run(json.loads(raw), route['argv'], args.model), ensure_ascii=False))

if __name__ == '__main__':
    main()
