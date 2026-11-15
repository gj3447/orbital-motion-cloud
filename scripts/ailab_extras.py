"""Wiki Git, Discussions and release attachments through Dell's native tools."""
import hashlib
import json
from pathlib import Path
import subprocess
import urllib.request
from scripts.ailab_import import GIB, atomic, digest, now, read, safe_error
from scripts.ailab_history import collect_history


def graphql(importer, query, **variables):
    if not query.lstrip().startswith('query '):
        raise ValueError('READ_ONLY_GRAPHQL_REQUIRED')
    argv = [importer.config['gh'], 'api', 'graphql', '-f', 'query=' + query]
    for key, value in variables.items():
        if value is not None:
            argv += ['-f', f'{key}={value}']
    response = json.loads(importer.remote.run(argv, timeout=120))
    if response.get('errors'):
        raise ValueError('GRAPHQL_QUERY_FAILED')
    return response['data']


def connection(importer, query, selector, **variables):
    rows, cursor, seen = [], None, set()
    for _ in range(1000):
        value = selector(graphql(importer, query, cursor=cursor, **variables))
        rows.extend(value['nodes'])
        info = value['pageInfo']
        if not info['hasNextPage']:
            return rows
        cursor = info['endCursor']
        if not cursor or cursor in seen:
            raise ValueError('GRAPHQL_CURSOR_STALLED')
        seen.add(cursor)
    raise ValueError('GRAPHQL_PAGE_BUDGET')


DISCUSSIONS = '''query ($owner:String!, $name:String!, $cursor:String) {
 repository(owner:$owner,name:$name) { discussions(first:100,after:$cursor) {
  nodes { id number title body url createdAt updatedAt author { login } category { name } }
  pageInfo { hasNextPage endCursor }
 } } }'''
COMMENTS = '''query ($id:ID!, $cursor:String) { node(id:$id) { ... on Discussion {
 comments(first:100,after:$cursor) { nodes { id body url createdAt updatedAt author { login } }
 pageInfo { hasNextPage endCursor } } } } }'''
REPLIES = '''query ($id:ID!, $cursor:String) { node(id:$id) { ... on DiscussionComment {
 replies(first:100,after:$cursor) { nodes { id body url createdAt updatedAt author { login } }
 pageInfo { hasNextPage endCursor } } } } }'''


def collect_extras(importer, repo, state):
    result = {'status': 'VERIFIED', 'observed_at': now()}
    if repo.get('has_wiki'):
        try:
            result['wiki'] = collect_history(importer, repo, state, wiki=True)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            # has_wiki means enabled, not that a wiki Git repository exists.
            result['wiki'] = {'status': 'UNAVAILABLE', 'error': safe_error(exc)}
            if repo.get('private') is False:
                root='https://github.com/'+repo['full_name']
                try:
                    request=urllib.request.Request(root+'/wiki',headers={'User-Agent':'OMC-readonly-acquisition'})
                    with urllib.request.urlopen(request,timeout=20) as response:
                        if response.status==200 and response.url.rstrip('/').lower()==root.lower():
                            result['wiki']={'status':'EMPTY','scope':'NO_PUBLISHED_PUBLIC_WIKI_OBSERVED',
                                            'observed_at':now(),'requested_url':root+'/wiki','redirected_to':response.url,
                                            'git_endpoint_error':safe_error(exc)}
                except (OSError,ValueError):
                    pass
    else:
        result['wiki'] = {'status': 'DISABLED'}
    try:
        enabled = repo.get('has_discussions')
        if enabled is None:
            enabled = importer.remote.api('repos/' + repo['full_name']).get('has_discussions', False)
        if enabled:
            owner, name = repo['full_name'].split('/')
            rows = connection(importer, DISCUSSIONS, lambda x: x['repository']['discussions'], owner=owner, name=name)
            for discussion in rows:
                discussion['comments'] = connection(importer, COMMENTS, lambda x: x['node']['comments'], id=discussion['id'])
                for comment in discussion['comments']:
                    comment['replies'] = connection(importer, REPLIES, lambda x: x['node']['replies'], id=comment['id'])
            version = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
            path = importer.root / 'discussions' / str(repo['id']) / (version + '.json')
            if not path.exists():
                atomic(path, {'repository': repo['full_name'], 'observed_at': now(), 'records': rows})
            result['discussions'] = {'status': 'VERIFIED', 'count': len(rows), 'path': str(path), 'sha256': digest(path)}
        else:
            result['discussions'] = {'status': 'DISABLED'}
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        result['discussions'] = {'status': 'FAILED', 'error': safe_error(exc)}
    release_records = state['components'].get('metadata', {}).get('endpoints', {}).get('releases', {})
    assets = []
    if release_records.get('status') != 'VERIFIED':
        result['release_assets'] = {'status': 'NOT_COLLECTED', 'reason': 'RELEASE_METADATA_REQUIRED'}
    else:
        for release in read(release_records['path'])['records']:
            for item in release.get('assets', []):
                key = str(item['id'])
                target = importer.root / 'release-assets' / str(repo['id']) / key
                manifest = target.with_suffix('.json')
                prior = read(manifest, {})
                if prior.get('status') == 'VERIFIED' and prior.get('updated_at') == item['updated_at'] and target.is_file():
                    assets.append(prior)
                    continue
                value = {'id': item['id'], 'name': item['name'], 'bytes': item['size'], 'updated_at': item['updated_at'],
                         'origin': item['url'], 'status': 'PENDING', 'path': str(target)}
                if item['size'] > importer.extras_remaining:
                    assets.append(value)
                    continue
                importer.extras_remaining -= item['size']
                temporary = target.with_suffix('.partial')
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                try:
                    size = importer.remote.download(f'repos/{repo["full_name"]}/releases/assets/{key}', temporary,
                                                    limit=item['size'] + 1, accept='application/octet-stream')
                    sha = digest(temporary)
                    if size != item['size'] or (item.get('digest') or '').startswith('sha256:') and sha != item['digest'][7:]:
                        raise ValueError('RELEASE_ASSET_DIGEST_OR_SIZE_MISMATCH')
                    temporary.replace(target)
                    value.update(status='VERIFIED', sha256=sha, source_digest=item.get('digest'), observed_at=now())
                    atomic(manifest, value)
                except (ValueError, OSError, subprocess.SubprocessError) as exc:
                    value.update(status='FAILED', error=safe_error(exc))
                assets.append(value)
        result['release_assets'] = {'status': 'VERIFIED' if all(x['status'] == 'VERIFIED' for x in assets) else 'PARTIAL', 'files': assets}
    if any(result[key]['status'] not in ('VERIFIED', 'EMPTY', 'DISABLED') for key in ('wiki', 'discussions', 'release_assets')):
        result['status'] = 'PARTIAL'
    return result
