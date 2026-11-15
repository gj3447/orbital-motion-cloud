import hashlib
import errno
import io
import json
import subprocess
import sqlite3
import sys
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from scripts.ailab_import import Importer, allowed_path, atomic, extract_source, lock, read


def fixture(directory, files, links=None):
    archive = directory / 'fixture.tar.gz'
    tree = {'tree': [], 'truncated': False}
    with tarfile.open(archive, 'w:gz') as tar:
        for name, content in files.items():
            entry = tarfile.TarInfo('repo-abc/' + name)
            entry.size = len(content)
            tar.addfile(entry, io.BytesIO(content))
            tree['tree'].append({'path': name, 'sha': hashlib.sha1(f'blob {len(content)}\0'.encode() + content).hexdigest(), 'type': 'blob', 'mode': '100644'})
        for name, target in (links or {}).items():
            entry = tarfile.TarInfo('repo-abc/' + name)
            entry.type = tarfile.SYMTYPE
            entry.linkname = target
            tar.addfile(entry)
    return archive, tree


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_original_bytes_and_git_hash(self):
        archive, tree = fixture(self.root, {'docs/한글.md': '원문 보존\n'.encode()})
        result = extract_source(archive, self.root / 'out', tree)
        self.assertEqual((self.root / 'out/docs/한글.md').read_text(), '원문 보존\n')
        self.assertEqual(result['files'][0]['git_blob'], tree['tree'][0]['sha'])
        self.assertEqual(result['verification'], 'GIT_BLOB_SHA1_AND_LOCAL_SHA256')

    def test_mismatch_rejected_before_publication(self):
        archive, tree = fixture(self.root, {'a.md': b'changed'})
        tree['tree'][0]['sha'] = '0' * 40
        with self.assertRaisesRegex(ValueError, 'GIT_BLOB_MISMATCH'):
            extract_source(archive, self.root / 'out', tree)

    def test_traversal_secret_and_external_link_are_not_extracted(self):
        archive, tree = fixture(self.root, {'../../escape': b'x', '.env': b'fixture', 'docs/a.md': b'ok'}, {'escape-link': '/outside'})
        result = extract_source(archive, self.root / 'out', tree)
        self.assertEqual({x['path'] for x in result['files']}, {'docs/a.md'})
        self.assertEqual(set(result['excluded_paths']), {'../../escape', '.env'})
        self.assertEqual(result['links'][0]['state'], 'REFERENCE_ONLY')
        self.assertFalse((self.root / 'out/escape-link').exists())

    def test_lfs_and_submodule_are_visible_gaps(self):
        archive, tree = fixture(self.root, {'model.bin': b'version https://git-lfs.github.com/spec/v1\noid sha256:abcd\nsize 4\n'})
        tree['tree'].append({'path': 'vendor/module', 'sha': '1' * 40, 'type': 'commit', 'mode': '160000'})
        tree['tree'].append({'path': 'export-ignored.md', 'sha': '2' * 40, 'type': 'blob', 'mode': '100644'})
        result = extract_source(archive, self.root / 'out', tree)
        self.assertEqual(result['lfs_pointers'], ['model.bin'])
        self.assertEqual(result['submodules'][0]['commit'], '1' * 40)
        self.assertEqual(result['archive_omitted_paths'], ['export-ignored.md'])

    def test_expanded_size_budget(self):
        archive, tree = fixture(self.root, {'a.md': b'12345'})
        with self.assertRaisesRegex(ValueError, 'EXPANDED_BYTE_LIMIT'):
            extract_source(archive, self.root / 'out', tree, max_bytes=4)

    def test_unchanged_blobs_share_bytes_across_snapshots(self):
        archive, tree = fixture(self.root, {'a.md': b'same bytes'})
        objects = self.root / 'objects'
        extract_source(archive, self.root / 'one', tree, object_root=objects)
        extract_source(archive, self.root / 'two', tree, object_root=objects)
        self.assertEqual((self.root / 'one/a.md').stat().st_ino, (self.root / 'two/a.md').stat().st_ino)
        obj = next(p for p in objects.rglob('*') if p.is_file())
        obj.chmod(0o600)
        obj.write_bytes(b'tampered')
        with self.assertRaisesRegex(ValueError, 'CACHED_BLOB_DIGEST_MISMATCH'):
            extract_source(archive, self.root / 'three', tree, object_root=objects)

    def test_nfs_anonymous_owner_still_materializes_verified_content(self):
        archive, tree = fixture(self.root, {'docs/a.md': b'original'})
        objects = self.root / 'objects'
        with patch('scripts.ailab_import.os.link', side_effect=PermissionError(errno.EPERM, 'NFS all_squash')):
            result = extract_source(archive, self.root / 'stage', tree, object_root=objects)
        (self.root / 'stage').rename(self.root / 'published')
        content = self.root / 'published/docs/a.md'
        self.assertEqual(content.read_bytes(), b'original')
        self.assertTrue(content.resolve().is_relative_to(objects))
        self.assertEqual(result['files'][0]['materialization'], 'VERIFIED_OBJECT_SYMLINK')

    def test_offline_collection_stops_after_three_failures(self):
        importer = Importer({'store': str(self.root), 'gateway': 'fixture'})
        importer.inventory['repos'] = [{'id': i, 'name': str(i), 'full_name': f'fixture/{i}', 'size': 1} for i in range(5)]
        with patch.object(importer, 'source', side_effect=ValueError('OFFLINE')) as call:
            result = importer.sync(['source'])
        self.assertEqual(call.call_count, 3)
        self.assertEqual(result['status'], 'STOPPED_AFTER_THREE_CONSECUTIVE_FAILURES')

    def test_empty_repository_is_not_an_acquisition_failure(self):
        importer = Importer({'store': str(self.root), 'gateway': 'fixture'})
        repo = {'id': 1, 'name': 'empty', 'full_name': 'fixture/empty', 'default_branch': 'main', 'size': 0}
        importer.inventory['repos'] = [repo]
        error = subprocess.CalledProcessError(1, 'gh', stderr=b'gh: Git Repository is empty. (HTTP 409)')
        with patch.object(importer.remote, 'api', side_effect=error):
            result = importer.sync(['source'])
        self.assertEqual(result['failed'], 0)
        self.assertEqual(importer.state(repo)['components']['source']['status'], 'EMPTY')

    def test_asset_hash_and_route_requirements(self):
        from scripts.ailab_assets import asset_plan
        importer = Importer({'store': str(self.root), 'gateway': 'fixture'})
        path = self.root / 'demo_data_locations.json'
        document = {'assets': {
            'good': {'locators': [{'host': 'tower', 'role': 'authoritative', 'path': '/data/kjra/DATA/a'}], 'sha256': 'a' * 64, 'bytes': 3},
            'unresolved': {'locators': [{'host': 'diamondperl', 'role': 'share', 'path': '/data/a'}], 'sha256': 'a' * 64, 'bytes': 3},
            'no_hash': {'locators': []},
            'escape': {'locators': [{'host': 'tower', 'role': 'share', 'path': '/data/kjra/DATA/../.ssh/key'}], 'sha256': 'a' * 64, 'bytes': 3}}}
        atomic(path, document)
        atomic(self.root / 'assets.json', {'locators': [{'source_path': path.name, 'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'repository': 'fixture/repo', 'repo_id': 1, 'commit': 'a' * 40}]})
        states = {x['asset_id']: x['state'] for x in asset_plan(importer)}
        self.assertEqual(states, {'good': 'PENDING', 'unresolved': 'SOURCE_ROUTE_UNRESOLVED', 'no_hash': 'MISSING_FILE_HASHES_OR_SIZE', 'escape': 'SOURCE_ROUTE_UNRESOLVED'})
        path.write_text('{}')
        with self.assertRaisesRegex(ValueError, 'LOCATOR_DIGEST_MISMATCH'):
            asset_plan(importer)

    def test_collector_lock(self):
        with lock(self.root / 'config.json'):
            with self.assertRaisesRegex(ValueError, 'COLLECTION_ALREADY_RUNNING'):
                with lock(self.root / 'config.json'):
                    pass

    def test_failed_refresh_preserves_last_verified_source(self):
        importer = Importer({'store': str(self.root), 'gateway': 'fixture'})
        repo = {'id': 1, 'name': 'repo', 'full_name': 'fixture/repo', 'size': 1}
        importer.inventory['repos'] = [repo]
        importer.save(repo, {'repo_id': 1, 'components': {'source': {'status': 'VERIFIED', 'commit': '1' * 40, 'manifest': '/fixture'}}})
        with patch.object(importer, 'source', side_effect=ValueError('OFFLINE')):
            result = importer.sync(['source'])
        source = importer.state(repo)['components']['source']
        self.assertEqual(source['commit'], '1' * 40)
        self.assertEqual(source['status'], 'VERIFIED')
        self.assertEqual(source['last_refresh_error'], 'OFFLINE')
        self.assertEqual(result['failed'], 1)

    def test_rename_preserves_github_identity(self):
        importer = Importer({'store': str(self.root), 'gateway': 'fixture'})
        repo = {'id': 42, 'full_name': 'fixture/old'}
        importer.save(repo, {'repo_id': 42, 'components': {}})
        repo['full_name'] = 'fixture/new'
        self.assertEqual(importer.state(repo)['repo_id'], 42)
        importer.save(repo, importer.state(repo))
        self.assertEqual(importer.state(repo)['full_name'], 'fixture/new')


class ExtendedCollectionTests(unittest.TestCase):
    setUp = ImportTests.setUp
    tearDown = ImportTests.tearDown

    def test_native_sqlite_snapshot_preserves_live_wal_source(self):
        from scripts.ailab_current import SQLITE_BACKUP
        source=self.root/'live.sqlite'; target=self.root/'copy.sqlite'
        connection=sqlite3.connect(source)
        try:
            connection.execute('PRAGMA journal_mode=WAL')
            connection.execute('CREATE TABLE samples(value TEXT)')
            connection.execute("INSERT INTO samples VALUES ('committed in WAL')");connection.commit()
            before={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in [source,Path(str(source)+'-wal')]}
            subprocess.run([sys.executable,'-c',SQLITE_BACKUP,source.as_uri()+'?mode=ro',str(target),'10485760'],check=True,capture_output=True)
            copied=sqlite3.connect(target)
            try:
                self.assertEqual(copied.execute('SELECT value FROM samples').fetchall(),[('committed in WAL',)])
                self.assertEqual(copied.execute('PRAGMA quick_check').fetchone()[0],'ok')
            finally:copied.close()
            self.assertEqual(before,{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in [source,Path(str(source)+'-wal')]})
            connection.execute("INSERT INTO samples VALUES ('writer still works')");connection.commit()
        finally:connection.close()

    def test_timer_condition_distinguishes_fresh_paused_and_resume(self):
        from deploy.run_ailab_sync import readiness
        with patch('deploy.run_ailab_sync.time.time',return_value=100):
            self.assertEqual(readiness({}, {'next_due_epoch':200})['status'],'FRESH')
            self.assertEqual(readiness({}, {'consecutive_failures':3})['status'],'PAUSED_AFTER_THREE_FAILURES')
            self.assertTrue(readiness({}, {'consecutive_failures':3,'next_due_epoch':200},True)['ready'])
            self.assertTrue(readiness({}, {})['ready'])

    def test_dependency_origins_accept_declared_public_hosts_only(self):
        from scripts.ailab_dependencies import public_origin
        self.assertEqual(public_origin('../child.git','https://github.com/owner/parent.git')[0],'https://github.com/owner/child.git')
        self.assertEqual(public_origin('https://gitlab.com/libeigen/eigen.git')[2],'gitlab.com')
        for url in ['file:///etc/passwd','https://user:secret@github.com/owner/repo.git','https://example.invalid/repo.git']:
            with self.assertRaises(ValueError):public_origin(url)

    def test_current_coverage_does_not_relabel_or_trust_changed_copies(self):
        from scripts.ailab_coverage import coverage
        im=Importer({'store':str(self.root),'gateway':'fixture'})
        repo={'id':1,'name':'repo','full_name':'fixture/repo'};im.inventory['repos']=[repo]
        im.save(repo,{'components':{p:{'status':'VERIFIED'} for p in ['history','metadata','extras']}})
        atomic(self.root/'lfs/index.json',{'objects':{}})
        atomic(self.root/'dependencies/index.json',{'bindings':[]})
        payload=self.root/'current.json';payload.write_bytes(b'new')
        current={'path':str(payload),'bytes':3,'sha256':hashlib.sha256(b'new').hexdigest()}
        atomic(self.root/'asset-state/key.json',{'mismatches':[{'path':'a.json'}],'current_captures':{'a.json':current}})
        row={'key':'key','repository':'fixture/repo','asset_id':'data','state':'PARTIAL','pending_files':0}
        with patch('scripts.ailab_coverage.asset_plan',return_value=[row]):
            result=coverage(im)
            self.assertTrue(result['declared_scope_ready'])
            self.assertEqual(result['declared_hash_matches'],0)
            payload.write_bytes(b'bad')
            self.assertFalse(coverage(im)['declared_scope_ready'])

    def test_lfs_uses_configured_binary_in_minimal_service_path(self):
        from scripts.ailab_lfs import inventory
        binary=self.root/'bin/git-lfs';binary.parent.mkdir();binary.write_text('fixture')
        im=Importer({'store':str(self.root),'gateway':'fixture','git_lfs':str(binary)})
        repo={'id':1,'name':'repo','full_name':'fixture/repo'};im.inventory['repos']=[repo]
        im.save(repo,{'components':{'history':{'status':'VERIFIED','version':'a'*64,'git_directory':str(self.root/'repo.git')}}})
        with patch.dict(os.environ,{'PATH':'/usr/bin:/bin'}),patch('scripts.ailab_lfs.subprocess.run',return_value=subprocess.CompletedProcess([],0,'{"files":null}','')) as run:
            inventory(im)
        self.assertTrue(run.call_args.kwargs['env']['PATH'].startswith(str(binary.parent)+os.pathsep))

    def test_native_lfs_null_list_is_an_empty_history(self):
        from scripts.ailab_lfs import inventory
        im=Importer({'store':str(self.root),'gateway':'fixture'})
        repo={'id':1,'name':'repo','full_name':'fixture/repo'};im.inventory['repos']=[repo]
        im.save(repo,{'components':{'history':{'status':'VERIFIED','version':'a'*64,'git_directory':str(self.root/'repo.git')}}})
        with patch('scripts.ailab_lfs.subprocess.run',return_value=subprocess.CompletedProcess([],0,'{"files":null}','')):
            result=inventory(im)
        self.assertEqual(result['objects'],{})
        self.assertEqual(result['repositories']['1']['files'],[])

    def test_data_archive_verifies_members_without_extracting_and_reports_drift(self):
        from scripts.ailab_archive import verify_archive
        path = self.root/'data.tar'
        expected = {'dir/ok.txt':{'sha256':hashlib.sha256(b'ok').hexdigest(),'bytes':2},
                    'changed.txt':{'sha256':hashlib.sha256(b'old').hexdigest(),'bytes':3},
                    'missing.txt':{'sha256':'a'*64,'bytes':1}}
        with tarfile.open(path,'w') as tar:
            for name,data in [('dir/ok.txt',b'ok'),('changed.txt',b'new')]:
                item=tarfile.TarInfo(name);item.size=len(data);tar.addfile(item,io.BytesIO(data))
        result=verify_archive(path,expected)
        self.assertEqual(result['files'],['dir/ok.txt'])
        self.assertEqual(result['missing'],['missing.txt'])
        self.assertEqual(result['mismatches'][0]['actual_sha256'],hashlib.sha256(b'new').hexdigest())
        self.assertFalse((self.root/'dir').exists())

    def test_data_archive_rejects_links_and_unlisted_paths(self):
        from scripts.ailab_archive import verify_archive
        for name,link in [('../escape',False),('link',True)]:
            path=self.root/'bad.tar'
            with tarfile.open(path,'w') as tar:
                item=tarfile.TarInfo(name)
                if link:item.type=tarfile.SYMTYPE;item.linkname='/outside'
                tar.addfile(item)
            with self.assertRaisesRegex(ValueError,'UNEXPECTED_DATA_ARCHIVE_MEMBER'):
                verify_archive(path,{'link':{'sha256':hashlib.sha256(b'').hexdigest(),'bytes':0}})

    def test_search_reads_verified_git_blobs_without_a_checkout(self):
        from scripts.ailab_history import search_history
        source = self.root/'source'
        source.mkdir()
        def git(*args):
            return subprocess.run(['git','-C',str(source),*args],capture_output=True,check=True).stdout.decode().strip()
        git('init','-q')
        (source/'README.md').write_text('원문 검증\n')
        (source/'.ssh').mkdir()
        (source/'.ssh/key.md').write_text('검증 private fixture\n')
        git('add','.')
        git('-c','core.hooksPath=/dev/null','-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','--no-gpg-sign','-qm','fixture')
        commit = git('rev-parse','HEAD')
        branch = git('branch','--show-current')
        bare = self.root/'repository.git'
        subprocess.run(['git','clone','--bare','--no-hardlinks','-q',str(source),str(bare)],check=True,capture_output=True)
        manifest = self.root/'history.json'
        atomic(manifest,{'refs':{'refs/heads/'+branch:commit}})
        history = {'manifest':str(manifest),'git_directory':str(bare)}
        rows = search_history(None,{'full_name':'fixture/repo','default_branch':branch},history,'검증',5)
        self.assertEqual([r['path'] for r in rows],['README.md'])
        self.assertEqual(rows[0]['sha256'],hashlib.sha256('원문 검증\n'.encode()).hexdigest())
        self.assertEqual(rows[0]['storage'],'VERIFIED_GIT_OBJECT')

    def test_asset_transfer_resumes_between_file_batches(self):
        from scripts.ailab_assets import fetch_assets
        importer = Importer({'store': str(self.root), 'gateway': 'fixture', 'asset_transfer': 'files'})
        repo = {'id': 1, 'full_name': 'fixture/repo'}
        importer.inventory['repos'] = [repo]
        locator = self.root / 'fixture_data_locations.json'
        content = {'a.bin':b'abc','b.bin':b'def'}
        files = {n:{'sha256':hashlib.sha256(b).hexdigest(),'bytes':len(b)} for n,b in content.items()}
        atomic(locator, {'assets':{'data':{'locators':[{'host':'tower','role':'authoritative','path':'/data/kjra/DATA/fixture'}],'files':files}}})
        atomic(self.root/'assets.json',{'locators':[{'source_path':locator.name,'path':str(locator),'sha256':hashlib.sha256(locator.read_bytes()).hexdigest(),'repository':'fixture/repo','repo_id':1,'commit':'a'*40}]})
        calls = []
        def rsync(argv, **kwargs):
            listing = Path(next(x.split('=',1)[1] for x in argv if x.startswith('--files-from=')))
            names = [n.decode() for n in listing.read_bytes().split(b'\0') if n]
            calls.append(names)
            for n in names:
                (Path(argv[-1])/n).write_bytes(content[n])
        with patch('scripts.ailab_assets.subprocess.run',side_effect=rsync):
            self.assertEqual(fetch_assets(importer,budget=3)['verified'],0)
            self.assertEqual(fetch_assets(importer,budget=3)['verified'],1)
            self.assertEqual(fetch_assets(importer,budget=3)['attempted'],0)
        self.assertEqual(calls,[['a.bin'],['b.bin']])

    def test_git_history_preserves_tag_objects_and_rejects_bad_refs(self):
        from scripts.ailab_history import parse_refs
        refs = parse_refs(('a'*40+'\trefs/heads/main\n'+'b'*40+'\trefs/tags/v1\n'+'c'*40+'\trefs/tags/v1^{}\n').encode())
        self.assertEqual(refs, {'refs/heads/main':'a'*40,'refs/tags/v1':'b'*40})
        with self.assertRaises(ValueError):
            parse_refs(('a'*40+'\trefs/heads/../../bad\n').encode())

    def test_owner_hash_manifest_uses_pinned_hash_and_observed_size(self):
        from scripts.ailab_assets import fetch_assets, asset_plan
        im = Importer({'store':str(self.root),'gateway':'fixture','asset_transfer':'files'})
        repo = {'id':1,'full_name':'fixture/repo'}
        im.inventory['repos']=[repo]
        im.save(repo,{'components':{'history':{'status':'VERIFIED'}}})
        source = self.root/'sample_data_locations.json'
        atomic(source,{'assets':{'capture':{'sha256_manifest':'docs/hashes.json','locators':[{'host':'tower','role':'authoritative','path':'/data/kjra/DATA/sample'}]}}})
        atomic(self.root/'assets.json',{'locators':[{'source_path':source.name,'path':str(source),'sha256':hashlib.sha256(source.read_bytes()).hexdigest(),'repo_id':1,'repository':'fixture/repo','commit':'a'*40}]})
        binding=json.dumps({'schema':'longinus-data-binding/v1','bindings':[{'file':'/old/location/sample.zdf','sha256':hashlib.sha256(b'abc').hexdigest()}]}).encode()
        def rsync(argv,**kwargs):
            (Path(argv[-1])/'sample.zdf').write_bytes(b'abc')
        with patch('scripts.ailab_history.read_blob',return_value=binding), patch.object(im.remote,'run',return_value=b'3\0') as stat, patch('scripts.ailab_assets.subprocess.run',side_effect=rsync):
            self.assertEqual(asset_plan(im)[0]['state'],'MISSING_FILE_SIZES')
            self.assertEqual(fetch_assets(im,budget=3)['verified'],1)
            self.assertEqual(asset_plan(im)[0]['state'],'VERIFIED')
            self.assertEqual(stat.call_args.args[0][-1],'/data/kjra/DATA/sample/sample.zdf')

    def test_graphql_repeated_cursor_is_a_failure(self):
        from scripts.ailab_extras import connection
        page = {'items': {'nodes': [], 'pageInfo': {'hasNextPage':True,'endCursor':'same'}}}
        with patch('scripts.ailab_extras.graphql', return_value=page):
            with self.assertRaisesRegex(ValueError,'GRAPHQL_CURSOR_STALLED'):
                connection(None,'query fixture',lambda x:x['items'])

    def test_explicit_asset_routes_keep_windows_and_env_paths_scoped(self):
        from scripts.ailab_assets import asset_route
        im = Importer({'store':str(self.root),'gateway':'fixture','asset_hosts':{
            'air-vision':{'via':'air-vision','platform':'windows','roots':['D:/data/P833']},
            'diamondperl':{'via':'diamondperl','roots':['/data/public-research']}},
            'asset_env':{'diamondperl':{'BEAD_RESEARCH_ROOT':'/data/public-research'}}})
        route = asset_route(im,[{'host':'air-vision','role':'authoritative','path':'D:/data/P833/source/한글.pdf'}])
        self.assertEqual(route['source_platform'],'windows')
        self.assertEqual(route['ssh_via'],'air-vision')
        self.assertIsNone(asset_route(im,[{'host':'air-vision','role':'authoritative','path':'C:/Users/acp/.ssh/id_rsa'}])['source'])
        route = asset_route(im,[{'host':'diamondperl','role':'authoritative','path':'<env:BEAD_RESEARCH_ROOT>/a.json'}])
        self.assertEqual(route['source'],'/data/public-research/a.json')
        self.assertIsNone(asset_route(im,[{'host':'diamondperl','role':'authoritative','path':'<env:UNKNOWN_ROOT>/a.json'}])['source'])


try:
    import pyshacl
    HAS_SHACL = True
except ImportError:
    HAS_SHACL = False


@unittest.skipUnless(HAS_SHACL, 'Use the locked graph runtime')
class GraphTests(unittest.TestCase):
    setUp = ImportTests.setUp
    tearDown = ImportTests.tearDown
    def graph_fixture(self):
        importer = Importer({'store': str(self.root), 'gateway': 'fixture', 'organization': 'fixture'})
        importer.inventory = {'observed_at': '2026-10-27T00:00:00+00:00', 'repos': [{'id': 42, 'full_name': 'fixture/repo'}]}
        return importer

    def test_shapes_query_and_changed_export(self):
        from scripts.ailab_graph import graph_command
        importer = self.graph_fixture()
        graph_command(importer, 'export', 'coverage')
        self.assertTrue(graph_command(importer, 'check', 'coverage')['conforms'])
        rows = graph_command(importer, 'query', 'coverage')
        self.assertEqual({r['component'] for r in rows}, {'source', 'metadata', 'history', 'extras', 'assets'})
        self.assertTrue(all(r['status'] == 'NOT_COLLECTED' and r['count'] == 1 for r in rows))
        importer.inventory['repos'][0]['full_name'] = 'fixture/renamed'
        with self.assertRaisesRegex(ValueError, 'GRAPH_STALE_OR_MODIFIED'):
            graph_command(importer, 'check', 'coverage')

    def test_forged_authority_and_missing_owner_rejected(self):
        from scripts.ailab_graph import build, validate_graph, EX, DCT
        from rdflib import Literal, URIRef
        graph = build(self.graph_fixture())
        repo = URIRef('urn:github:repository:42')
        graph.set((repo, EX.authority, Literal('USER_PRIMARY')))
        with self.assertRaisesRegex(ValueError, 'SHACL_FAILED'):
            validate_graph(graph)
        graph.set((repo, EX.authority, Literal('SOURCE_DOCUMENT')))
        graph.remove((repo, DCT.publisher, None))
        with self.assertRaisesRegex(ValueError, 'SHACL_FAILED'):
            validate_graph(graph)

    def test_history_graph_rejects_missing_bytes_and_changed_refs(self):
        from scripts.ailab_graph import build, graph_command
        importer = self.graph_fixture()
        refs = {'refs/heads/main':'a'*40,'refs/tags/v1':'b'*40}
        version = hashlib.sha256(json.dumps(refs,sort_keys=True).encode()).hexdigest()
        manifest = self.root/'history.json'
        atomic(manifest,{'repo_id':42,'origin':'https://github.com/fixture/repo.git','refs':refs})
        bare = self.root/'repository.git'
        h = {'status':'VERIFIED','observed_at':'2026-10-28T00:00:00+00:00','version':version,'manifest':str(manifest),'git_directory':str(bare)}
        importer.save(importer.inventory['repos'][0],{'components':{'history':h}})
        with self.assertRaisesRegex(ValueError,'HISTORY_BYTES_MISSING'):
            build(importer)
        bare.mkdir()
        rows = graph_command(importer,'query','history')
        self.assertEqual({r['refName']:r['objectId'] for r in rows},refs)
        doc = read(manifest); doc['refs']['refs/heads/main']='c'*40;atomic(manifest,doc)
        with self.assertRaisesRegex(ValueError,'HISTORY_REF_DIGEST_MISMATCH'):
            build(importer)

    def test_local_capture_query_preserves_observation_authority(self):
        from scripts.ailab_graph import build, query, validate_graph, EX
        from rdflib import Literal, RDF
        importer=self.graph_fixture();payload=self.root/'backup';payload.write_bytes(b'fixture')
        atomic(self.root/'databases/index.json',{'captures':{'db:app':{'container':'db','database':'app',
            'kind':'postgres','path':str(payload),'sha256':hashlib.sha256(b'fixture').hexdigest(),'bytes':7,
            'status':'VERIFIED','observed_at':'2026-10-29T00:00:00+00:00','consistency':'PG_DUMP_TRANSACTION_SNAPSHOT'}}})
        graph=build(importer);validate_graph(graph)
        rows=query(graph,'local');self.assertEqual(rows[0]['sourcePath'],'db:app')
        node=next(graph.subjects(RDF.type,EX.LocalCapture));graph.set((node,EX.authority,Literal('USER_PRIMARY')))
        with self.assertRaisesRegex(ValueError,'SHACL_FAILED'):validate_graph(graph)


if __name__ == '__main__':
    unittest.main()
