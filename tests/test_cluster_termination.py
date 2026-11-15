import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import cluster_job as job


class TerminationTests(unittest.TestCase):
    def fixture(self):
        unit='omc-ci-'+'a'*24
        value={'unit':unit,'request_sha256':'b'*64,'client_wait_completed':False}
        observed={'LoadState':'loaded','ActiveState':'active','MainPID':'123',
                  'InvocationID':'c'*32,'ControlGroup':'/omc.slice/omc-ci.slice/'+unit+'.service',
                  'Description':'OMC request '+'b'*64}
        return value,observed

    def test_live_descendants_keep_the_reservation(self):
        value,observed=self.fixture();observed.update(ActiveState='inactive',MainPID='0')
        with patch.object(job,'systemd_state',return_value=observed),patch.object(job,'systemd_cgroup_empty',return_value=False):
            self.assertFalse(job.termination_observation(value)['confirmed'])

    def test_only_original_invocation_can_be_observed(self):
        value,observed=self.fixture();job.remember_unit(value,observed)
        for changes in [{'InvocationID':'d'*32},{'Description':'foreign'}, {'ControlGroup':'/other.service'}]:
            with patch.object(job,'systemd_state',return_value={**observed,**changes}),self.assertRaises(ValueError):
                job.termination_observation(copy.deepcopy(value))

    def test_collected_unit_requires_an_original_invocation_or_successful_wait(self):
        value,observed=self.fixture()
        with patch.object(job,'systemd_state',return_value={'LoadState':'not-found'}),patch.object(job,'systemd_cgroup_empty',return_value=True):
            self.assertFalse(job.termination_observation(value)['confirmed'])
            job.remember_unit(value,observed)
            self.assertTrue(job.termination_observation(value)['confirmed'])
            value.pop('unit_identity');value['client_wait_completed']=True
            self.assertTrue(job.termination_observation(value)['confirmed'])

    def test_empty_stopped_unit_is_confirmed(self):
        value,observed=self.fixture();observed.update(ActiveState='inactive',MainPID='0')
        with patch.object(job,'systemd_state',return_value=observed),patch.object(job,'systemd_cgroup_empty',return_value=True):
            self.assertTrue(job.termination_observation(value)['confirmed'])

    def test_recovery_releases_only_after_verified_end_and_keeps_failed_outcome(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);directory=root/'runs/job';directory.mkdir(parents=True)
            identity={'host_uid':'host:inspect-eval-01','policy_sha256':'a'*64,'runner_sha256':'b'*64,'python_sha256':'c'*64}
            value,observed=self.fixture();job.remember_unit(value,observed)
            value.update(identity,status='UNKNOWN',enforcement='SYSTEMD_CGROUP',terminal_candidate='FAILED',stop_reason='TIMEOUT',returncode=-9,key='job')
            path=directory/'run.json';path.write_text(json.dumps(value));p={'root':str(root)}
            with patch.object(job,'identity',return_value=identity),patch.object(job,'systemd_state',return_value=observed),patch.object(job,'systemd_cgroup_empty',return_value=False):
                self.assertEqual(job.recover_termination(p,directory)['status'],'UNKNOWN')
                self.assertEqual(len(job.active(p)),1)
            with patch.object(job,'identity',return_value=identity),patch.object(job,'systemd_state',return_value={'LoadState':'not-found'}),patch.object(job,'systemd_cgroup_empty',return_value=True):
                r=job.recover_termination(p,directory)
                self.assertEqual(r['status'],'FAILED');self.assertEqual(r['reason'],'TIMEOUT');self.assertEqual(job.active(p),[])
                self.assertEqual(job.recover_termination(p,directory),r)


if __name__=='__main__':unittest.main()
