import copy
import unittest

from scripts import kv_tier_contract as kv


def registration():
    return {'schema':'omc-kv-tier-registration/2', 'host_uid':'host:dgx',
            'image':kv.IMAGE, 'model':'Qwen/Qwen3-4B', 'revision':kv.REVISION,
            'model_cache':'/cache/models--Qwen--Qwen3-4B', 'work_root':'/var/lib/omc-kv-tier',
            'uid':994, 'gid':981, 'gpu_uuid':'GPU-ffed5bca-3452-8e9e-03fb-b2a4d8f40bc5',
            'entry_sha256':'e'*64, 'native_entry':'/usr/local/lib/omc/kv-entry/'+'e'*64+'/omc-kv-entry',
            'vllm_version':'0.25.1', 'lmcache_version':'0.5.1'}


class KVContractTests(unittest.TestCase):
    def setUp(self):
        self.plan = kv.plan(registration(), 'c'*32, 'disk')
        self.observation = {'host_uid':'host:dgx', 'status':'OK', 'boot_id':'boot',
            'observed_at_epoch':1000, 'hardware':{'memory_available_bytes':34*kv.GIB,
            'disk_available_bytes':80*kv.GIB, 'memory_pressure':'some avg10=0.00 avg60=0.00\n',
            'cpu_topology':{'online_logical_cpu_count':20}},
            'gpus':[{'uuid':registration()['gpu_uuid'], 'memory_total_mib':None}]}

    def test_plan_is_not_an_allocation(self):
        result = kv.admission(self.plan, self.observation, [], now=1001)
        self.assertTrue(result['eligible'])
        self.assertFalse(result['allocation_performed'])
        self.assertTrue(result['owner_reservation_required'])
        self.assertEqual(result['memory_bytes'], 16*kv.GIB)

    def test_insufficient_uma_not_rescued_by_gpu_telemetry(self):
        self.observation['hardware']['memory_available_bytes'] = 21*kv.GIB
        self.observation['gpus'][0]['memory_total_mib'] = 128*1024
        self.assertIn('MEMORY_RESERVE', kv.admission(self.plan,self.observation,[],now=1001)['reasons'])

    def test_stale_pressure_and_unknown_reservations_fail_closed(self):
        result = kv.admission(self.plan,self.observation,None,now=1100)
        self.assertIn('OBSERVATION_STALE_OR_FUTURE',result['reasons'])
        self.assertIn('RESERVATIONS_UNKNOWN',result['reasons'])
        self.observation['hardware'].pop('memory_pressure')
        self.assertIn('MEMORY_PRESSURE',kv.admission(self.plan,self.observation,[],now=1001)['reasons'])

    def test_source_mount_never_writable_and_no_host_network(self):
        args = kv.docker_argv(self.plan)
        self.assertIn('type=bind,src=/cache/models--Qwen--Qwen3-4B,dst=/models,readonly',args)
        self.assertEqual(args[args.index('--network=none')],'--network=none')
        self.assertNotIn('--privileged',args)
        self.assertNotIn('-p',args)
        self.assertIn('LMCACHE_LOCAL_CPU=False',args)
        self.assertIn('USER=omc-kv',args)
        self.assertIn('TORCHINDUCTOR_CACHE_DIR=/tmp/torchinductor',args)
        self.assertIn('/tmp:rw,exec,nosuid,nodev,size=1073741824,mode=1777',args)
        self.assertIn('536870912',args)

    def test_baseline_uses_same_model_budget_without_connector(self):
        baseline = kv.plan(registration(),'c'*32,'baseline')
        self.assertEqual(baseline['limits'],self.plan['limits'])
        self.assertEqual(baseline['model_path'],self.plan['model_path'])
        self.assertNotIn('--kv-transfer-config',kv.docker_argv(baseline))

    def test_modified_plan_and_mount_injection_rejected(self):
        self.plan['limits']['memory_bytes'] *= 2
        with self.assertRaisesRegex(ValueError,'changed after review'):
            kv.docker_argv(self.plan)
        r=registration();r['model_cache']='/cache,src=/'
        with self.assertRaisesRegex(ValueError,'Canonical mount'):
            kv.plan(r,'c'*32,'disk')
        r=registration();r['uid']=0
        with self.assertRaisesRegex(ValueError,'Unprivileged'):
            kv.plan(r,'c'*32,'disk')

    def container(self):
        p=self.plan
        argv=kv.docker_argv(p)
        return {'Id':'d'*64,'Name':'/'+p['container_name'],'Image':registration()['image'],
                'Config':{'User':'994:981','Labels':{'omc.operation':p['operation_id'],'omc.plan':p['plan_sha256']},
                          'Entrypoint':['/omc/endpoint'],'Cmd':argv[argv.index(registration()['image'])+1:],
                          'WorkingDir':'/tmp','Env':[argv[i+1] for i,a in enumerate(argv) if a=='--env']},
                'HostConfig':{'Memory':kv.MEMORY,'MemorySwap':kv.MEMORY,'NanoCpus':4*10**9,
                              'PidsLimit':256,'ReadonlyRootfs':True,'NetworkMode':'none','Privileged':False,'PortBindings':{},
                              'DeviceRequests':[{'DeviceIDs':[registration()['gpu_uuid']],'Count':0}],
                              'CapDrop':['ALL'],'CapAdd':None,'SecurityOpt':['no-new-privileges'],
                              'RestartPolicy':{'Name':'no'},'ShmSize':512*1024**2,
                              'Tmpfs':{'/tmp':kv.TMPFS_OPTIONS},
                              'LogConfig':{'Type':'local','Config':{'max-size':'10m','max-file':'2'}}},
                'Mounts':[{'Type':'bind','Destination':dest,'Source':src,'RW':rw} for dest,src,rw in
                          [('/models','/cache/models--Qwen--Qwen3-4B',False),('/run/omc',p['directory']+'/run',True),('/disk',p['directory']+'/disk',True),('/omc/endpoint',registration()['native_entry'],False)]]}

    def test_identity_readback_before_using_or_stopping_container(self):
        value=self.container()
        self.assertEqual(kv.verify_container(self.plan,value),'d'*64)
        value['Config']['Labels']['omc.plan']='other-operation'
        with self.assertRaisesRegex(ValueError,'identity differs'):
            kv.verify_container(self.plan,value)

    def test_limits_and_original_model_mutation_rejected(self):
        for mutate in [lambda c:c['HostConfig'].update(Memory=0),
                       lambda c:c['HostConfig'].update(NetworkMode='host'),
                       lambda c:c['Mounts'][0].update(RW=True)]:
            value=self.container();mutate(value)
            with self.assertRaises(ValueError):kv.verify_container(self.plan,value)

    def test_model_timeout_environment_device_drift_rejected(self):
        for mutate in [lambda c:c['Config'].update(Cmd=['sleep','infinity']),
                       lambda c:c['Config']['Env'].append('LMCACHE_CONFIG_FILE=/other'),
                       lambda c:c['HostConfig']['DeviceRequests'][0].update(Count=-1),
                       lambda c:c['HostConfig'].update(Tmpfs={}),
                       lambda c:c['HostConfig']['RestartPolicy'].update(Name='always')]:
            value=self.container();mutate(value)
            with self.assertRaises(ValueError):kv.verify_container(self.plan,value)

    def test_absent_or_malformed_observation_is_ineligible(self):
        for obs in [None,{}, {'hardware':None}, {'hardware':{'memory_pressure':12}}]:
            self.assertFalse(kv.admission(self.plan,obs,[],now=1001)['eligible'])

    def test_service_only_memory_is_insufficient_for_query_and_control(self):
        self.observation['hardware']['memory_available_bytes'] = 23*kv.GIB
        self.assertIn('MEMORY_RESERVE',kv.admission(self.plan,self.observation,[],now=1001)['reasons'])

    def test_owner_prepares_stopped_container_and_pins_native_entry(self):
        self.assertEqual(kv.docker_argv(self.plan)[1], 'create')
        row=self.container(); row['Mounts'][-1]['RW']=True
        with self.assertRaisesRegex(ValueError,'mount identity'):
            kv.verify_container(self.plan,row)

    def test_metadata_is_stable_for_runtime_changes_but_binds_limits(self):
        row=self.container(); expected=kv.digest(kv.metadata(row))
        row['State']={'Running':True}; row['Config']['Env'].append('UNRELATED_IMAGE_VAR=value')
        self.assertEqual(kv.digest(kv.metadata(row)),expected)
        row['HostConfig']['Memory']=0
        self.assertNotEqual(kv.digest(kv.metadata(row)),expected)


if __name__=='__main__':unittest.main()
