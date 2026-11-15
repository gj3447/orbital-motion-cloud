#!/usr/bin/env python3
"""Build the explicit personal Windows test bundle; never execute or deploy it."""
import argparse
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    "scripts/resource_selection.py", "scripts/resource_stress_cases.py", "scripts/execution_plan.py",
    "scripts/execution_contract.py", "scripts/execution_variants.py", "scripts/windows_job.py",
    "research/k01_workload_contract/workload.py", "tests/test_resource_selection.py", "tests/test_windows_job.py",
)
PACKAGES = ("scripts/__init__.py", "research/__init__.py", "research/k01_workload_contract/__init__.py", "tests/__init__.py")


def bundle(cases=20000, pressure=128):
    if type(cases) is not int or not 1 <= cases <= 20000 or type(pressure) is not int or not 1 <= pressure <= 128:
        raise ValueError("Bound: four workers, 20000 cases and 128 MiB per worker")
    files = {name: (ROOT/name).read_text() for name in FILES}
    for name in PACKAGES:
        files[name] = (ROOT/name).read_text() if (ROOT/name).exists() else ""
    contract = (ROOT/"research/k01_workload_contract/contract.json").read_bytes()
    # Windows text-mode writes would change the pinned contract's LF bytes.
    files["test_resource_deployment.py"] = (
        "from pathlib import Path\nimport json,unittest,time\n"
        "from concurrent.futures import ProcessPoolExecutor\nimport multiprocessing\n"
        "Path('research/k01_workload_contract/contract.json').write_bytes(" + repr(contract) + ")\n"
        "from tests.test_resource_selection import SelectionTests\n"
        "from tests.test_windows_job import WindowsOwnerTests\n"
        "from scripts.resource_stress_cases import fuzz_worker\n"
        "class HardStress(unittest.TestCase):\n"
        " def test_four_workers_memory_pressure_and_mutations(self):\n"
        "  start=time.monotonic()\n"
        "  with ProcessPoolExecutor(max_workers=4,mp_context=multiprocessing.get_context('spawn')) as pool:\n"
        f"   rows=list(pool.map(fuzz_worker,[(20261110+i,{cases},{pressure}) for i in range(4)]))\n"
        f"  self.assertEqual(sum(r['cases'] for r in rows),{cases*4})\n"
        f"  self.assertEqual(sum(r['mutations_rejected'] for r in rows),{cases*4})\n"
        "  print('RESOURCE_STRESS_RESULT '+json.dumps({'status':'PASS','rows':rows,"
        f"'cases':{cases*4},'mutations_rejected':{cases*4},'pressure_mib':{pressure*4},"
        "'workers':4,'seconds':time.monotonic()-start}),flush=True)\n"
    )
    return {"schema": "omc-python-test-bundle/1", "files": files, "tests": ["test_resource_deployment"]}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--cases-per-worker", type=int, default=20000)
    p.add_argument("--pressure-mib", type=int, default=128)
    args = p.parse_args()
    value = bundle(args.cases_per_worker, args.pressure_mib)
    raw = json.dumps(value, ensure_ascii=False).encode()
    if len(raw) > 1024**2:
        raise ValueError("Bundle exceeds the registered owner input limit")
    args.out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with args.out.open("xb") as output:
        os.chmod(args.out, 0o600)
        output.write(raw)
    print(json.dumps({"path": str(args.out), "bytes": len(raw), "files": len(value["files"]), "execution": False}))


if __name__ == "__main__":
    main()
