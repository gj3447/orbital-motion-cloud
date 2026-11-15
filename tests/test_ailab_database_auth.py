import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts.ailab_databases import OWNER_SETTINGS_MONGO, MONGO_LIST, mongo_export_script


class OwnerMongoSettingsTests(unittest.TestCase):
    def setUp(self):
        self.home=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.directory=self.home/'.config/urazi-research';self.directory.mkdir(parents=True)
        self.settings=self.directory/'settings.json';self.secret=self.directory/'mongo-uri'
        self.value='mongodb://fixture:do-not-log@127.0.0.1:27031/uraziland_research?authSource=admin'
        self.secret.write_text(self.value);self.secret.chmod(0o600)
        self.settings.write_text(json.dumps({'database':'uraziland_research','mongo_uri_file':str(self.secret)}))
        self.settings.chmod(0o600)
        self.ports={'27017/tcp':[{'HostIp':'127.0.0.1','HostPort':'27031'}]}

    def execute(self, action='list'):
        script=MONGO_LIST if action=='list' else mongo_export_script('uraziland_research')
        argv=['owner','urazi-research-mongo',action,script,json.dumps({'settings_file':str(self.settings)})]
        output=SimpleNamespace(buffer=io.BytesIO())
        with patch.object(Path,'home',return_value=self.home),patch.object(sys,'argv',argv), \
             patch.object(sys,'stdout',output), \
             patch('subprocess.check_output',return_value=json.dumps(self.ports).encode()), \
             patch('subprocess.run',return_value=SimpleNamespace(returncode=0)) as run:
            try:exec(OWNER_SETTINGS_MONGO,{})
            except SystemExit as error:return error.code,run,output.buffer.getvalue()

    def test_existing_protected_uri_is_only_passed_in_source_side_stdin(self):
        code,run,output=self.execute()
        self.assertEqual(code,0);self.assertEqual(output,b'')
        args=run.call_args.args[0];payload=run.call_args.kwargs['input']
        self.assertNotIn('do-not-log',' '.join(args))
        self.assertIn(b'fixture:do-not-log@127.0.0.1:27017/uraziland_research',payload)
        self.assertIn('--file',args);self.assertEqual(args[-1],'/dev/stdin')
        self.assertIn(b'authorizedDatabases:true',payload)

    def test_dump_uses_the_same_source_uri_without_exposing_it_in_arguments(self):
        code,run,_=self.execute('dump')
        self.assertEqual(code,0)
        self.assertNotIn('do-not-log',' '.join(run.call_args.args[0]))
        self.assertIn(b'OMC_OWNER_URI',run.call_args.kwargs['input'])
        self.assertIn(b'--config=/dev/stdin',run.call_args.kwargs['input'])

    def test_wrong_endpoint_never_connects_using_a_foreign_container_identity(self):
        self.ports['27017/tcp'][0]['HostPort']='27032'
        code,run,_=self.execute();self.assertEqual(code,4);run.assert_not_called()

    def test_unprotected_uri_and_foreign_hosts_are_rejected(self):
        self.secret.chmod(0o644)
        code,run,_=self.execute();self.assertEqual(code,3);run.assert_not_called()
        self.secret.chmod(0o600);self.secret.write_text(self.value.replace('127.0.0.1','elsewhere.invalid'))
        code,run,_=self.execute();self.assertEqual(code,4);run.assert_not_called()

    def test_database_identity_and_system_database_are_not_substituted(self):
        self.settings.write_text(json.dumps({'database':'different','mongo_uri_file':str(self.secret)}))
        code,run,_=self.execute();self.assertEqual(code,4);run.assert_not_called()
        self.settings.write_text(json.dumps({'database':'admin','mongo_uri_file':str(self.secret)}))
        self.secret.write_text(self.value.replace('/uraziland_research?','/admin?'))
        code,run,_=self.execute();self.assertEqual(code,4);run.assert_not_called()

    def test_symlinked_secret_is_not_followed(self):
        actual=self.directory/'actual';self.secret.rename(actual);self.secret.symlink_to(actual)
        with self.assertRaises(OSError):self.execute()
