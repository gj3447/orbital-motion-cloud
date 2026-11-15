#!/usr/bin/env python3
"""Restore pinned public source bytes; never silently repin changed web content."""
import argparse
import hashlib
import json
from pathlib import Path
import urllib.request

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', default='graph/agent-cloud-research.json')
    args = parser.parse_args()
    model = json.loads((ROOT / args.model).read_text())
    pins = {}
    for node in model['nodes']:
        if node.get('origin') != 'EXTERNAL_PRIMARY':
            continue
        for source in [node, *node.get('files', [])]:
            if source['path'] in pins:
                assert pins[source['path']]['sha256'] == source['sha256'], 'Conflicting source pins'
            pins[source['path']] = source
    sources = list(pins.values())
    assert len(sources) <= 64
    for source in sources:
        path = (ROOT / source['path']).resolve()
        assert any(path.is_relative_to(ROOT / prefix) for prefix in
                   ['.local/agent-cloud-research/sources', '.local/opensource-validation',
                    '.local/p2p-hswm/sources', '.local/p2p-research/papers'])
        assert source['url'].startswith('https://')
        if path.exists():
            raw = path.read_bytes()
        else:
            request = urllib.request.Request(source['url'], headers={'User-Agent': 'OMC-research/1.0 (local source verification)'})
            with urllib.request.urlopen(request, timeout=30) as response:
                assert response.url.startswith('https://')
                raw = response.read(6 * 1024 * 1024 + 1)
        assert len(raw) == source['bytes'] <= 6 * 1024 * 1024, f"Source size changed: {source['url']}"
        assert hashlib.sha256(raw).hexdigest() == source['sha256'], f"Source changed; retain the old pin and review a new version: {source['url']}"
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            with path.open('xb') as output:
                output.write(raw)
        print(source['path'], 'MATCH')


if __name__ == '__main__':
    main()
