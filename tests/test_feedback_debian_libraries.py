import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import os

from scripts import feedback_debian_libraries as libraries


class DebianLibrariesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.cache = self.root / "cache"
        self.state = self.root / "state"
        self.debs = self.root / "debs"
        for path in (self.cache, self.state, self.debs):
            path.mkdir(mode=0o700)
        self.context = {"schema": "omc-feedback-managed-cache-context/1", "cache": self.cache, "state": self.state}
        self.archives = {}
        for package in libraries.PACKAGES:
            path = self.debs / (package + ".deb")
            path.write_bytes(("archive:" + package).encode())
            self.archives[package] = path
        self.archive_sha256 = {package: hashlib.sha256(path.read_bytes()).hexdigest()
                               for package, path in self.archives.items()}

    def tearDown(self):
        self.temp.cleanup()

    def catalog(self, package, config=None):
        path = self.archives[package]
        return {"package": package, "version": "1.0", "architecture": "all" if package.startswith("fonts-") else "amd64",
                "filename": "pool/" + path.name, "sha256": self.archive_sha256[package]}

    def control(self, path):
        package = Path(path).stem
        row = self.catalog(package)
        return {key: row[key] for key in ("package", "version", "architecture")}

    def extract(self, argv, check, timeout):
        target = Path(argv[-1])
        (target / "usr/bin").mkdir(parents=True, exist_ok=True)
        (target / "usr/share/fonts").mkdir(parents=True, exist_ok=True)
        (target / "usr/bin/fc-match").write_text("fixture")
        (target / "usr/share/fonts/NotoSansCJK-Regular.ttc").write_bytes(b"noto")

    def prepared(self):
        snapshot = {"os_release_sha256": "a" * 64, "sources_sha256": "b" * 64,
                    "keyring_sha256": "c" * 64, "indexes": [{"name": "trixie", "sha256": "d" * 64, "bytes": 1}]}
        with (
            patch.object(libraries, "_apt_snapshot", return_value=snapshot),
            patch.object(libraries, "candidate", side_effect=self.catalog),
            patch.object(libraries, "_deb_control", side_effect=self.control),
            patch.object(libraries.subprocess, "run", side_effect=self.extract),
            patch.object(libraries, "_private_font", return_value={"path": "private-noto", "sha256": "e" * 64}),
        ):
            return libraries.prepare(self.context, self.debs, fixture=True)

    def test_prepares_exact_archives_once_and_replays_the_same_manifest(self):
        first = self.prepared()
        self.assertEqual((first["status"], first["replayed"]), ("READY", False))
        final = self.cache / "feedback-runtime/libraries"
        self.assertTrue((final / "READY").is_file())
        manifest = json.loads((final / "packages.json").read_text())
        self.assertEqual(manifest["schema"], libraries.SCHEMA)
        self.assertEqual([row["package"] for row in manifest["packages"]], list(libraries.PACKAGES))
        with (
            patch.object(libraries, "_apt_snapshot", return_value=manifest["apt_snapshot"]),
            patch.object(libraries, "candidate", side_effect=self.catalog),
            patch.object(libraries, "_deb_control", side_effect=self.control),
            patch.object(libraries, "_private_font", return_value={"path": "private-noto", "sha256": "e" * 64}),
        ):
            second = libraries.prepare(self.context, self.debs, fixture=True)
        self.assertTrue(second["replayed"])

    def test_rejects_missing_or_changed_archives_without_publishing_ready(self):
        self.archives["fonts-noto-cjk"].unlink()
        with (
            patch.object(libraries, "_apt_snapshot", return_value={}),
            patch.object(libraries, "candidate", side_effect=self.catalog),
            patch.object(libraries, "_deb_control", side_effect=self.control),
        ):
            with self.assertRaisesRegex(ValueError, "incomplete"):
                libraries.prepare(self.context, self.debs, fixture=True)
        self.assertFalse((self.cache / "feedback-runtime/libraries").exists())

    def test_rejects_a_foreign_incomplete_library_tree(self):
        final = self.cache / "feedback-runtime/libraries"
        final.mkdir(parents=True)
        (final / "foreign").write_text("do not replace")
        with (
            patch.object(libraries, "_apt_snapshot", return_value={}),
            patch.object(libraries, "candidate", side_effect=self.catalog),
            patch.object(libraries, "_deb_control", side_effect=self.control),
        ):
            with self.assertRaisesRegex(ValueError, "Foreign private libraries"):
                libraries.prepare(self.context, self.debs, fixture=True)

    def test_recovers_exact_library_tree_after_font_publish_interruption(self):
        snapshot = {"os_release_sha256": "a" * 64, "sources_sha256": "b" * 64,
                    "keyring_sha256": "c" * 64, "indexes": [{"name": "trixie", "sha256": "d" * 64, "bytes": 1}]}
        original = os.replace
        calls = 0

        def interrupted(source, target):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("font publish interrupted")
            return original(source, target)

        with (
            patch.object(libraries, "_apt_snapshot", return_value=snapshot),
            patch.object(libraries, "candidate", side_effect=self.catalog),
            patch.object(libraries, "_deb_control", side_effect=self.control),
            patch.object(libraries.subprocess, "run", side_effect=self.extract),
            patch.object(libraries, "_private_font", return_value={"path": "private-noto", "sha256": "e" * 64}),
            patch.object(libraries.os, "replace", side_effect=interrupted),
        ):
            with self.assertRaisesRegex(OSError, "font publish"):
                libraries.prepare(self.context, self.debs, fixture=True)
        final = self.cache / "feedback-runtime/libraries"
        self.assertTrue((final / "packages.json").is_file())
        self.assertFalse((final / "READY").exists())
        recovered = self.prepared()
        self.assertTrue(recovered["recovered"])
        self.assertTrue((final / "READY").is_file())

    def test_download_uses_only_the_project_scratch_and_fixed_versions(self):
        source = self.root / "debian.sources"
        source.write_text("Types: deb\n")
        expected = {name: self.catalog(name) for name in libraries.PACKAGES}
        seen = {}

        def download(argv, cwd, env, capture_output, timeout):
            seen["argv"], seen["cwd"], seen["env"] = argv, Path(cwd), env
            if argv == ["apt-get", "update"]:
                return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
            for package in libraries.PACKAGES:
                (Path(cwd) / (package + ".deb")).write_bytes(self.archives[package].read_bytes())
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

        with (
            patch.object(libraries, "SOURCES", source),
            patch.object(libraries.subprocess, "run", side_effect=download),
            patch.object(libraries, "_apt_snapshot", return_value={"indexes": []}),
            patch.object(libraries, "candidate", side_effect=self.catalog),
        ):
            debs, staging, _, discovered, config, lists = libraries._download_context(self.context, refresh_index=True)
        try:
            self.assertEqual(seen["argv"][:2], ["apt-get", "download"])
            self.assertEqual(seen["argv"][2:], [name + "=1.0" for name in libraries.PACKAGES])
            self.assertEqual(seen["cwd"], staging)
            self.assertEqual(seen["env"]["TMPDIR"], str(staging))
            self.assertTrue((staging / "sources.list.d/debian.sources").is_file())
            self.assertTrue(str(lists).startswith(str(staging)))
            self.assertEqual(discovered, expected)
            self.assertEqual(Path(seen["env"]["APT_CONFIG"]), config)
            self.assertEqual({path.stem for path in debs.glob("*.deb")}, set(libraries.PACKAGES))
            self.assertFalse(any(path.name.endswith(".deb") for path in staging.iterdir()))
        finally:
            libraries.shutil.rmtree(staging)

    def test_failed_download_removes_only_its_managed_staging_directory(self):
        lists = self.root / "installed-apt-lists"
        lists.mkdir()
        before = set(self.state.iterdir())
        failure = SimpleNamespace(returncode=9, stdout=b"", stderr=b"mirror unavailable")
        with (
            patch.object(libraries, "LISTS", lists),
            patch.object(libraries, "_apt_snapshot", return_value={"indexes": []}),
            patch.object(libraries, "candidate", side_effect=self.catalog),
            patch.object(libraries.subprocess, "run", return_value=failure),
        ):
            with self.assertRaisesRegex(ValueError, "DEBIAN_DOWNLOAD_FAILED"):
                libraries._download_context(self.context, refresh_index=False)
        self.assertEqual(set(self.state.iterdir()), before)

    def test_deb_control_parses_real_labeled_output(self):
        output = "Package: fontconfig\nVersion: 2.15.0-2.3\nArchitecture: amd64\n"
        with patch.object(libraries.subprocess, "check_output", return_value=output):
            self.assertEqual(libraries._deb_control(self.archives["fontconfig"]), {
                "package": "fontconfig", "version": "2.15.0-2.3", "architecture": "amd64",
            })
