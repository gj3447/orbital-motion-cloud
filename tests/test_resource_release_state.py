import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deploy import configure_agent_tmp as tmp
from scripts.resource_state import location


class ReleaseStateTests(unittest.TestCase):
    def test_linked_release_shares_only_the_original_owners_state(self):
        with tempfile.TemporaryDirectory() as td:
            parent=Path(td).resolve()
            primary=parent/'repo';state=primary/'.local';state.mkdir(parents=True,mode=0o700)
            linked=parent/'release';local=linked/'.local';local.mkdir(parents=True,mode=0o700)
            admin=primary/'.git/worktrees/release';admin.mkdir(parents=True)
            (admin/'commondir').write_text('../..');(admin/'gitdir').write_text(str(linked/'.git'))
            (linked/'.git').write_text('gitdir: '+str(admin))
            self.assertEqual(location(linked),local)
            s=state.stat()
            reg=local/'resource-state.json'
            tmp.atomic(reg,json.dumps({'schema':'omc-resource-state/1','root':str(state),
                                       'identity':[s.st_dev,s.st_ino]}).encode(),0o600)
            self.assertEqual(location(linked),state)
            reg.chmod(0o644)
            with self.assertRaisesRegex(ValueError,'binding'):location(linked)
            reg.chmod(0o600)
            state.rename(primary/'prior');state.mkdir(mode=0o700)
            with self.assertRaisesRegex(ValueError,'binding'):location(linked)

    def test_temp_writer_rejects_missing_mount_or_root_alias(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td).resolve();sub=root/'private';sub.mkdir(mode=0o700)
            policy={'mount':str(root),'directory':str(sub),'fsid':os.statvfs(sub).f_fsid,'max_bytes':2**63}
            with self.assertRaisesRegex(ValueError,'missing'):tmp.check(policy)
            policy.update(mount='/',directory='/')
            with self.assertRaisesRegex(ValueError,'directory'):tmp.check(policy)

    def test_legacy_bridge_preserves_explicit_sqlite_tmpdir(self):
        with tempfile.TemporaryDirectory() as td:
            home=Path(td)
            config=home/'.config/omc/agent-temp.json'
            config.parent.mkdir(parents=True)
            config.write_text(json.dumps({'legacy':'/legacy','directory':'/dedicated'}))
            with patch.object(Path,'home',return_value=home),patch.object(tmp,'check'), \
                    patch.dict(os.environ,{'TMPDIR':'/legacy','SQLITE_TMPDIR':'/owner-volume'}), \
                    patch.object(tempfile,'tempdir',None):
                tmp.bind_legacy_agent()
                self.assertEqual(os.environ['TMPDIR'],'/dedicated')
                self.assertEqual(tempfile.tempdir,'/dedicated')
                self.assertEqual(os.environ['SQLITE_TMPDIR'],'/owner-volume')
