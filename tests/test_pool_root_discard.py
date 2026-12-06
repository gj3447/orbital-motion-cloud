import json
import unittest
from deploy.pool_root_discard import cycle


class DiscardTests(unittest.TestCase):
    def replay(self,used,after=0,wrong=False):
        calls=[]
        def command(args):
            calls.append(args)
            if args[:2]==['pct','config']:return 'rootfs: local:vm-123-disk-0,size=1G'
            if args[:2]==['pct','status']:return 'status: running'
            if args[:2]==['pvesm','path']:return '/dev/example/vm-123-disk-0'
            if args[0]=='lvs':
                return json.dumps({'report':[{'lv':[
                    dict(vg_name='example',lv_name='pool',lv_uuid='pool-id',lv_attr='twi',chunk_size='65536',lv_size=str(65536*100)),
                    dict(vg_name='example',lv_name='vm-123-disk-0',lv_uuid='root-id',lv_attr='Vwi',pool_lv='other' if wrong else 'pool')]}]})
            if args[0]=='dmsetup':
                current=after if any(c[:2]==['pct','fstrim'] for c in calls) else used
                return f'0 100 thin-pool 1 1/100 {current}/100 - rw discard_passdown queue_if_no_space - 1'
            self.assertEqual(args,['pct','fstrim','123','--ignore-mountpoints','1'])
            return 'large logical discard'
        policy=dict(ct_id=123,vg='example',pool='pool',pool_uuid='pool-id',root_volume='local:vm-123-disk-0',
                    root_uuid='root-id',start_percent=80)
        return cycle(policy,command),calls

    def test_low_pool_does_not_trim(self):
        result,calls=self.replay(79)
        self.assertEqual(result['status'],'BELOW_THRESHOLD')
        self.assertFalse(any(c[:2]==['pct','fstrim'] for c in calls))

    def test_net_concurrent_writes_remain_visible(self):
        result,_=self.replay(98,99)
        self.assertEqual(result['net_pool_decrease_bytes'],-65536)

    def test_wrong_backing_refused(self):
        with self.assertRaisesRegex(ValueError,'identity'):
            self.replay(98,wrong=True)
