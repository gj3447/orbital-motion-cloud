import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('budget', Path(__file__).parents[1] / 'scripts/proxmox_memory_budget.py')
budget = importlib.util.module_from_spec(spec)
spec.loader.exec_module(budget)
G = budget.GIB
POLICY = dict(lxc_max_bytes=40*G, lxc_high_bytes=36*G, lxc_swap_bytes=8*G,
              host_reserve_bytes=10*G, apply_margin_bytes=2*G)


class MemoryBudgetTests(unittest.TestCase):
    def test_physical_budget_preserves_vm_allocations_and_host_reserve(self):
        self.assertEqual(budget.plan(POLICY, 94*G, 44*G, 20*G, 4*G)['memory.max'], 40*G)
        with self.assertRaisesRegex(ValueError, 'host reserve'):
            budget.plan(POLICY, 94*G, 45*G, 20*G, 4*G)

    def test_refuses_shrinking_into_running_work(self):
        for current, swap in [(35*G, 0), (20*G, 9*G)]:
            with self.assertRaisesRegex(ValueError, 'safe live'):
                budget.plan(POLICY, 94*G, 44*G, current, swap)

    def test_vm_snapshots_are_not_counted_twice_and_unknowns_fail(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/'100.conf'
            p.write_text('memory: 8192\n[old]\nmemory: 65536\n')
            self.assertEqual(budget.vm_budget(d), 8*G)
            p.write_text('name: missing\n')
            with self.assertRaises(ValueError): budget.vm_budget(d)

    def test_unchanged_limits_are_not_rewritten_under_pressure_but_vm_drift_is_checked(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); vms=root/'vms';vms.mkdir()
            (vms/'100.conf').write_text('memory: 45056\n')
            mem=root/'meminfo';mem.write_text(f'MemTotal: {94*G//1024} kB\n')
            values={'memory.current':39*G,'memory.swap.current':7*G,
                    'memory.high':36*G,'memory.max':40*G,'memory.swap.max':8*G}
            for name,value in values.items(): (root/name).write_text(str(value))
            self.assertEqual(budget.inspect(POLICY,root,vms,mem)['status'],'ENFORCED')
            (vms/'100.conf').write_text('memory: 46080\n')
            with self.assertRaisesRegex(ValueError,'host reserve'):
                budget.inspect(POLICY,root,vms,mem)

    def test_invalid_policies_fail(self):
        for change in [{'host_reserve_bytes':0},{'lxc_high_bytes':40*G},{'apply_margin_bytes':0},{'extra':1}]:
            with self.assertRaises(ValueError): budget.plan({**POLICY,**change},94*G,44*G,0,0)


if __name__ == '__main__': unittest.main()
