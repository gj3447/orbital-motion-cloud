"""Synthetic native HSWM store → compiled exporter → OMC consumer integration.

The fixture is created below TMPDIR and removed afterwards.  Its temporary
launcher pins one explicit compiled-driver entry for this test; it is neither
the live HSWM fixed package launcher nor a claim to pin the complete Node
dependency closure.  This test never selects or operates a production store.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import shlex
import stat
import subprocess
import tempfile
import unittest

from scripts import rebalance
from scripts import rebalance_canonical as canonical
from scripts import rebalance_runtime as runtime
from scripts.placement import atomic, digest
from tests.test_rebalance import NOW, cluster


OMC_ROOT = Path(__file__).resolve().parents[1]
HSWM_RUNTIME = OMC_ROOT.parent / "HSWM" / "src" / "hswm" / "effect-runtime"
NODE = shutil.which("node")
VITE_NODE = HSWM_RUNTIME / "node_modules" / ".bin" / "vite-node"
COMPILED_EXPORTER = HSWM_RUNTIME / "dist" / "canonical-atom-v2-omc-readset-export-process.js"
FIXTURE = HSWM_RUNTIME / "test" / "fixtures" / "canonical-atom-v2-dnrd5-v2-two-cas.ts"
RUNTIME_SOURCE = HSWM_RUNTIME / "src" / "canonical-atom-v2-durable-runtime.ts"


def _native_available():
    return NODE is not None and VITE_NODE.is_file() and COMPILED_EXPORTER.is_file() and FIXTURE.is_file() and RUNTIME_SOURCE.is_file()


def _tree(root):
    """Return exact relative names, modes, and bytes digests for a small test store."""
    rows = {}
    for path in sorted(root.rglob("*"), key=lambda item: item.relative_to(root).as_posix()):
        relative = path.relative_to(root).as_posix()
        item = path.lstat()
        mode = stat.S_IMODE(item.st_mode)
        if stat.S_ISDIR(item.st_mode):
            rows[relative] = ("directory", mode, None)
        elif stat.S_ISREG(item.st_mode):
            rows[relative] = ("file", mode, hashlib.sha256(path.read_bytes()).hexdigest())
        else:
            raise AssertionError("unsupported synthetic durable entry: " + relative)
    return rows


@unittest.skipUnless(_native_available(), "requires existing node, vite-node, HSWM native fixture, and compiled exporter")
class NativeCanonicalConsumerTests(unittest.TestCase):
    def test_compiled_native_exporter_connects_to_omc_without_store_write(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR") or None) as temporary:
            base = Path(temporary)
            base.chmod(0o700)
            owner, durable = base / "owner", base / "durable"
            owner.mkdir(mode=0o700); durable.mkdir(mode=0o700); (owner / ".hswm-local").mkdir(mode=0o700)
            schema, seed = owner / "schema.json", base / "seed.ts"
            seed.write_text(
                "import { Effect } from 'effect';\n"
                f"import {{ CanonicalAtomV2DurableRuntime }} from {json.dumps(str(RUNTIME_SOURCE))};\n"
                f"import {{ prepareDnrd5V2TwoCasFixture, makeDnrd5V2TwoCasFileLayer, dnrd5V2TwoCasSchemaBytes }} from {json.dumps(str(FIXTURE))};\n"
                "import { writeFile } from 'node:fs/promises';\n"
                "const [root, schema] = process.argv.slice(2);\n"
                "await Effect.runPromise(prepareDnrd5V2TwoCasFixture().pipe(Effect.provide(makeDnrd5V2TwoCasFileLayer(root))));\n"
                "const snapshot = await Effect.runPromise(Effect.gen(function* () { const runtime = yield* CanonicalAtomV2DurableRuntime; return yield* runtime.snapshot }).pipe(Effect.provide(makeDnrd5V2TwoCasFileLayer(root))));\n"
                "await writeFile(schema, dnrd5V2TwoCasSchemaBytes, { mode: 0o600 });\n"
                "process.stdout.write(JSON.stringify({ journalLineageId: snapshot.journalLineageId, readSet: snapshot.canonical.atoms.map((atom) => atom.key) }));\n",
                encoding="utf-8")
            seeded = subprocess.run([str(VITE_NODE), str(seed), str(durable), str(schema)], cwd=HSWM_RUNTIME,
                                    env={**os.environ, "TSX_DISABLE_CACHE": "1"}, capture_output=True, text=True, timeout=30)
            self.assertEqual(seeded.returncode, 0, seeded.stderr)
            native = json.loads(seeded.stdout)
            before = (stat.S_IMODE(durable.stat().st_mode), _tree(durable))

            registry, state, observations = cluster()
            context_digest = digest(state["semantic_context"])
            config = owner / ".hswm-local" / "config.json"
            atomic(config, {"durableRoot": str(durable), "journalLineageId": native["journalLineageId"],
                            "schemaPath": "../schema.json", "readSet": native["readSet"],
                            "semanticContextDigest": context_digest})
            driver = owner / "compiled-exporter.mjs"
            driver.write_text(
                f"import {{ main }} from {json.dumps(str(COMPILED_EXPORTER))};\n"
                "process.exitCode = await main(process.argv.slice(2));\n",
                encoding="utf-8")
            driver.chmod(0o600)
            launcher = owner / "export"
            launcher.write_text("#!/bin/sh\nset -eu\n[ \"$#\" -eq 3 ] && [ \"$1\" = export ] && [ \"$2\" = --semantic-context-digest ] || exit 2\n"
                                f"exec {shlex.quote(NODE)} {shlex.quote(str(driver))} --config {shlex.quote(str(config))} --semantic-context-digest \"$3\"\n",
                                encoding="utf-8")
            launcher.chmod(0o700)
            paths = [config, schema, driver]
            closure = {"schema": canonical.DEPENDENCY_MANIFEST_SCHEMA, "config_path": ".hswm-local/config.json",
                       "schema_path": "schema.json", "files": [{"path": path.relative_to(owner).as_posix(),
                       "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "size_bytes": path.stat().st_size} for path in paths]}
            manifest = owner / "closure.json"; atomic(manifest, closure)
            registration = {"schema": canonical.REGISTRATION_PINNED_SCHEMA, "owner_root": str(owner), "launcher_path": "export",
                            "launcher_sha256": hashlib.sha256(launcher.read_bytes()).hexdigest(), "arguments": ["export"], "timeout_seconds": 30,
                            "dependency_manifest_path": "closure.json", "dependency_manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest()}
            registry_path, state_path, registration_path, connected_path = base / "registry.json", base / "state.json", base / "registration.json", base / "connected.json"
            atomic(registry_path, registry); atomic(state_path, state); atomic(registration_path, registration)

            connected = canonical.connect(registry_path, state_path, registration_path, connected_path)
            self.assertEqual(connected["status"], "CONNECTED_READ_ONLY")
            self.assertEqual(canonical.check_connection(connected_path, state_path)["status"], "VERIFIED_READ_ONLY")
            linked = json.loads(connected_path.read_text())
            plan = rebalance.make_plan(linked, state, observations, now=NOW)
            # This fixture's transfer cost exceeds its compute gain.
            self.assertEqual(plan["status"], "HOLD")
            self.assertEqual(plan["placements"], state["placements"])
            self.assertEqual(plan["semantic_context_digest"], context_digest)
            preflight = runtime.canonical_preflight(linked, state["semantic_context"])
            self.assertEqual(preflight, {"registration": linked["canonical_readset_registration"],
                                         "binding": linked["canonical_readset_binding"]})
            self.assertEqual((stat.S_IMODE(durable.stat().st_mode), _tree(durable)), before)


if __name__ == "__main__":
    unittest.main()
