"""Prepare verified Debian browser libraries in one managed feedback cache.

The prepare command downloads exact Debian archives into a managed reservation.
An optional refresh uses private signed APT indexes. System package state is
read-only. An existing private tree must match its recorded inputs to be reused.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

from . import feedback_scratch_adapter as scratch

SCHEMA = "omc-feedback-debian-libraries/1"
MAX_DEB_BYTES = 128 * 1024**2
MAX_TOTAL_BYTES = 512 * 1024**2
ARCH = "amd64"
KEYRING = Path("/usr/share/keyrings/debian-archive-keyring.gpg")
SOURCES = Path("/etc/apt/sources.list.d/debian.sources")
LISTS = Path("/var/lib/apt/lists")
PACKAGES = (
    "fontconfig", "fontconfig-config", "libfontconfig1", "libfreetype6",
    "libexpat1", "libpng16-16t64", "libbrotli1", "libbz2-1.0", "zlib1g",
    "fonts-noto-cjk", "fonts-liberation", "libnss3", "libnspr4",
    "libsqlite3-0", "libasound2t64", "libasound2-data",
)


def require(value, message):
    if not value:
        raise ValueError(message)


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def direct_directory(path, label):
    path = Path(path).absolute()
    require(path.is_dir() and not path.is_symlink() and path.resolve() == path, label + " must be a direct directory")
    return path


def managed_context():
    """Return cache only after the running scratch reservation was verified."""
    state = scratch.managed_scratch_state()
    cache = direct_directory(Path(os.environ.get("STORAGE_PROJECT_CACHE", "")), "Managed scratch cache")
    return {"schema": "omc-feedback-managed-cache-context/1", "cache": cache, "state": state}


def _release_context(cache, state, *, fixture=False):
    cache = direct_directory(cache, "Managed scratch cache")
    state = direct_directory(state, "Managed scratch state")
    if not fixture:
        live = managed_context()
        require(cache == live["cache"] and state == live["state"], "Managed scratch context differs from the active reservation")
    return {"schema": "omc-feedback-managed-cache-context/1", "cache": cache, "state": state}


def _read_os_release(path=Path("/etc/os-release")):
    raw = Path(path).read_text()
    values = {}
    for line in raw.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key] = value.strip().strip('"')
    require(values.get("ID") == "debian" and values.get("VERSION_CODENAME") == "trixie",
            "Debian trixie is required for private Debian libraries")
    return values


def _apt_snapshot(*, os_release=Path("/etc/os-release"), sources=SOURCES, keyring=KEYRING, lists=LISTS):
    _read_os_release(os_release)
    require(subprocess.check_output(["dpkg", "--print-architecture"], text=True, timeout=10).strip() == ARCH,
            "Debian amd64 is required for private Debian libraries")
    keyring = Path(keyring)
    target_keyring = keyring.resolve()
    require(keyring.is_file() and target_keyring.is_file() and target_keyring.is_relative_to(keyring.parent.resolve()),
            "Debian archive keyring is unavailable")
    source_raw = Path(sources).read_text()
    required = (
        "URIs: http://deb.debian.org/debian",
        "Suites: trixie trixie-updates",
        "URIs: http://security.debian.org",
        "Suites: trixie-security",
        "Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg",
    )
    require(all(item in source_raw.replace("https://", "http://") for item in required), "Registered Debian signed sources differ")
    index_paths = sorted(path for path in Path(lists).iterdir()
                         if path.is_file() and ("_InRelease" in path.name or "binary-amd64_Packages" in path.name)
                         and ("deb.debian.org" in path.name or "security.debian.org" in path.name)
                         and "trixie" in path.name)
    require(index_paths, "No local Debian trixie APT index is available")
    return {
        "os_release_sha256": sha256(os_release),
        "sources_sha256": hashlib.sha256(source_raw.encode()).hexdigest(),
        "keyring_sha256": sha256(keyring),
        "indexes": [{"name": path.name, "sha256": sha256(path), "bytes": path.stat().st_size} for path in index_paths],
    }


def _deb822(raw):
    fields = {}
    for line in raw.splitlines():
        if ": " in line:
            key, value = line.split(": ", 1)
            fields[key] = value
    return fields


def candidate(package, config=None):
    prefix = ["apt-cache"] if config is None else ["apt-cache", "-c", str(config)]
    policy = subprocess.check_output([*prefix, "policy", package], text=True, timeout=10)
    match = re.search(r"^  Candidate: (\S+)$", policy, re.M)
    require(match and match.group(1) != "(none)", "No local APT candidate for " + package)
    version = match.group(1)
    rows = subprocess.check_output([*prefix, "show", package + "=" + version], text=True, timeout=10).split("\n\n")
    fields = next((_deb822(row) for row in rows if _deb822(row).get("Package") == package and
                   _deb822(row).get("Version") == version and _deb822(row).get("Architecture") in {ARCH, "all"}), None)
    require(fields and all(isinstance(fields.get(field), str) and fields[field] for field in
                           ("Package", "Version", "Architecture", "Filename", "SHA256")),
            "APT candidate metadata is incomplete for " + package)
    return {field.lower(): fields[field] for field in ("Package", "Version", "Architecture", "Filename", "SHA256")}


def _deb_control(path):
    text = subprocess.check_output(["dpkg-deb", "-f", str(path), "Package", "Version", "Architecture"],
                                   text=True, timeout=10)
    fields = _deb822(text)
    require(set(fields) == {"Package", "Version", "Architecture"} and all(fields.values()),
            "Debian archive control metadata is incomplete")
    return {"package": fields["Package"], "version": fields["Version"], "architecture": fields["Architecture"]}


def _private_font(root, font_cache, config):
    binary = root / "usr/bin/fc-match"
    fonts = root / "usr/share/fonts"
    require(binary.is_file() and not binary.is_symlink() and fonts.is_dir() and not fonts.is_symlink(),
            "Private fc-match or fonts are unavailable")
    font_cache = Path(font_cache)
    config = Path(config)
    font_cache.mkdir(mode=0o700, exist_ok=True)
    require(font_cache.is_dir() and not font_cache.is_symlink() and font_cache.resolve() == font_cache,
            "Private font cache path changed")
    config.write_text("<?xml version=\"1.0\"?><!DOCTYPE fontconfig SYSTEM \"fonts.dtd\"><fontconfig>"
                      "<dir>" + str(fonts) + "</dir><cachedir>" + str(font_cache) + "</cachedir></fontconfig>")
    env = {"PATH": "/usr/bin:/bin", "FONTCONFIG_FILE": str(config),
           "LD_LIBRARY_PATH": str(root / "usr/lib/x86_64-linux-gnu")}
    value = subprocess.check_output([str(binary), "-f", "%{file}", ":lang=ko"], env=env, text=True, timeout=30).strip()
    path = Path(value)
    require(path.is_file() and path.resolve().is_relative_to(fonts.resolve()) and "Noto" in path.name and "CJK" in path.name,
            "Private Korean Noto CJK font is unavailable")
    return {"path": str(path), "sha256": sha256(path)}


def _empty_or_missing(path, label):
    if not path.exists():
        return
    require(path.is_dir() and not path.is_symlink() and path.resolve() == path, label + " is not a direct directory")
    require(not any(path.iterdir()), label + " contains foreign data")
    path.rmdir()


def _manifest_bytes(manifest):
    return json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()


def _font_marker(manifest):
    return hashlib.sha256(_manifest_bytes(manifest)).hexdigest()


def _publish_or_verify_font(context, final, font_cache, manifest):
    marker_name = ".debian-libraries-owner.json"
    if font_cache.exists():
        if font_cache.is_dir() and not font_cache.is_symlink() and not any(font_cache.iterdir()):
            font_cache.rmdir()
        else:
            require(font_cache.is_dir() and not font_cache.is_symlink(), "Private feedback font cache is foreign")
            marker = font_cache / marker_name
            require(marker.is_file() and not marker.is_symlink() and
                    json.loads(marker.read_text()) == {"manifest_sha256": _font_marker(manifest)},
                    "Private feedback font cache binds different Debian inputs")
    if not font_cache.exists():
        staging = Path(tempfile.mkdtemp(prefix=".debian-font-cache-", dir=final.parent))
        try:
            temporary = context["state"] / ".debian-font-build.conf"
            try:
                _private_font(final, staging, temporary)
            finally:
                temporary.unlink(missing_ok=True)
            (staging / marker_name).write_text(json.dumps({"manifest_sha256": _font_marker(manifest)}))
            os.replace(staging, font_cache)
        finally:
            if staging.exists():
                shutil.rmtree(staging)
    temporary = context["state"] / ".debian-font-verify.conf"
    try:
        return _private_font(final, font_cache, temporary)
    finally:
        temporary.unlink(missing_ok=True)


def _ready(final, manifest):
    ready = final / "READY"
    if ready.exists():
        require(ready.is_file() and not ready.is_symlink() and
                ready.read_text() == _font_marker(manifest), "Private libraries READY differs")
        return
    ready.write_text(_font_marker(manifest))
    ready.chmod(0o600)


def _private_apt(context, staging, *, lists):
    """Build an APT configuration with no system sourceparts, hooks, cache or log writes."""
    require(Path(lists).is_dir() and not Path(lists).is_symlink(), "Private APT lists path is unavailable")
    source_parts = staging / "sources.list.d"
    source_parts.mkdir(mode=0o700)
    source_copy = source_parts / "debian.sources"
    # The private acquisition uses only the two Debian suites reviewed for this host.
    # Never forward additional stanzas or local trust overrides from a host sources file.
    if lists == LISTS:
        # APT keys its cached lists by URI path. Match the registered host list locations.
        mirror, security = "http://deb.debian.org/debian", "http://security.debian.org"
    else:
        mirror, security = "https://deb.debian.org/debian", "https://security.debian.org/debian-security"
    source_copy.write_text(
        f"Types: deb\nURIs: {mirror}\nSuites: trixie trixie-updates\n"
        "Components: main\nSigned-By: /usr/share/keyrings/debian-archive-keyring.gpg\n\n"
        f"Types: deb\nURIs: {security}\nSuites: trixie-security\n"
        "Components: main\nSigned-By: /usr/share/keyrings/debian-archive-keyring.gpg\n"
    )
    config = staging / "apt.conf"
    config.write_text(
        'Dir::Etc::main "-";\nDir::Etc::parts "-";\nDir::Etc::sourcelist "-";\n'
        + 'Dir::Etc::sourceparts "' + str(source_parts) + '";\n'
        + 'Dir::State::lists "' + str(lists) + '";\n'
        + 'Dir::Cache::archives "' + str(staging / "archives") + '";\n'
        + 'Dir::Log "' + str(staging / "log") + '";\n'
        + 'Acquire::Languages "none";\nAcquire::AllowInsecureRepositories "false";\n'
        + 'APT::Get::AllowUnauthenticated "false";\nAPT::Get::List-Cleanup "false";\n'
        + 'DPkg::Pre-Invoke {"";};\nDPkg::Post-Invoke {"";};\n'
    )
    (staging / "archives/partial").mkdir(parents=True, mode=0o700)
    (staging / "log").mkdir(mode=0o700)
    return config, source_copy


def _download_exact(context, expected, *, config, staging):
    """Download fixed candidate versions with an already frozen private APT configuration."""
    require(Path(staging).is_dir() and Path(staging).resolve() == Path(staging), "Private APT staging changed")
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "APT_CONFIG": str(config), "TMPDIR": str(staging)}
    arguments = ["apt-get", "download", *[name + "=" + expected[name]["version"] for name in PACKAGES]]
    result = subprocess.run(arguments, cwd=staging, env=env, capture_output=True, timeout=120)
    require(len(result.stdout) <= 65536 and len(result.stderr) <= 65536, "Debian download diagnostics exceed bound")
    require(result.returncode == 0, "DEBIAN_DOWNLOAD_FAILED: " + result.stderr.decode(errors="replace")[-240:])
    downloaded = Path(staging) / "debs"
    downloaded.mkdir(mode=0o700)
    for path in Path(staging).glob("*.deb"):
        os.replace(path, downloaded / path.name)
    return downloaded


def _download_context(context, *, refresh_index):
    """Return private lists/config/snapshot/candidates, cleaning staging on errors."""
    root = context["state"]
    staging = Path(tempfile.mkdtemp(prefix=".debian-download-", dir=root))
    try:
        if refresh_index:
            lists = staging / "lists"
            lists.mkdir(mode=0o700)
            config, source_copy = _private_apt(context, staging, lists=lists)
            env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "APT_CONFIG": str(config), "TMPDIR": str(staging)}
            result = subprocess.run(["apt-get", "update"], cwd=staging, env=env, capture_output=True, timeout=120)
            require(len(result.stdout) <= 65536 and len(result.stderr) <= 65536, "Debian index diagnostics exceed bound")
            require(result.returncode == 0, "DEBIAN_INDEX_REFRESH_FAILED: " + result.stderr.decode(errors="replace")[-240:])
        else:
            lists = LISTS
            config, source_copy = _private_apt(context, staging, lists=lists)
            env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "APT_CONFIG": str(config), "TMPDIR": str(staging)}
        snapshot = _apt_snapshot(sources=source_copy, lists=lists)
        expected = {name: candidate(name, config) for name in PACKAGES}
        downloaded = _download_exact(context, expected, config=config, staging=staging)
        return downloaded, staging, snapshot, expected, config, lists
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def prepare_download(context, *, fixture=False, refresh_index=False):
    """Download fixed Debian candidate archives once, then verify and publish them."""
    cache = context["cache"] if isinstance(context, dict) else None
    state = context["state"] if isinstance(context, dict) else None
    context = _release_context(cache, state, fixture=fixture)
    debs, staging, snapshot, expected, config, lists = _download_context(context, refresh_index=refresh_index)
    try:
        require(_apt_snapshot(sources=staging / "sources.list.d/debian.sources", lists=lists) == snapshot and
                {name: candidate(name, config) for name in PACKAGES} == expected,
                "Debian candidate snapshot changed during download")
        return prepare(context, debs, fixture=fixture, snapshot=snapshot, expected=expected)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def prepare(context, debs, *, fixture=False, snapshot=None, expected=None):
    """Verify supplied .deb archives and atomically publish private libraries."""
    cache = context["cache"] if isinstance(context, dict) else None
    state = context["state"] if isinstance(context, dict) else None
    context = _release_context(cache, state, fixture=fixture)
    debs = direct_directory(debs, "Debian archive directory")
    runtime = context["cache"] / "feedback-runtime"
    runtime.mkdir(mode=0o700, exist_ok=True)
    require(runtime.resolve() == runtime and not runtime.is_symlink(), "Feedback runtime path changed")
    lock_path = runtime / ".debian-libraries.lock"
    fd = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if snapshot is None or expected is None:
            require(snapshot is None and expected is None, "Debian snapshot and candidates must be supplied together")
            snapshot = _apt_snapshot()
            expected = {name: candidate(name) for name in PACKAGES}
        require(isinstance(snapshot, dict) and isinstance(expected, dict) and set(expected) == set(PACKAGES),
                "Debian candidate snapshot is incomplete")
        available, total = {}, 0
        for path in sorted(debs.glob("*.deb")):
            require(path.is_file() and not path.is_symlink() and path.resolve() == path and path.stat().st_size <= MAX_DEB_BYTES,
                    "Debian archive is not a bounded regular file")
            control = _deb_control(path)
            if control["package"] not in expected:
                continue
            require(control == {key: expected[control["package"]][key] for key in control},
                    "Debian archive candidate differs for " + control["package"])
            digest = sha256(path)
            require(digest == expected[control["package"]]["sha256"], "Debian archive SHA-256 differs for " + control["package"])
            require(control["package"] not in available, "Duplicate Debian archive for " + control["package"])
            total += path.stat().st_size
            require(total <= MAX_TOTAL_BYTES, "Private Debian archives exceed the total bound")
            available[control["package"]] = {"path": path, "sha256": digest, **control}
        require(set(available) == set(expected), "Private Debian archive set is incomplete")
        manifest = {"schema": SCHEMA, "apt_snapshot": snapshot, "packages": [
            {"package": name, **expected[name], "archive_sha256": available[name]["sha256"]} for name in PACKAGES
        ]}
        final, font_cache = runtime / "libraries", runtime / "font-cache"
        if final.exists():
            if final.is_dir() and not final.is_symlink() and not any(final.iterdir()):
                final.rmdir()
            else:
                require(final.is_dir() and not final.is_symlink() and (final / "packages.json").is_file(),
                        "Foreign private libraries are incomplete")
        if final.exists():
            stored = json.loads((final / "packages.json").read_text())
            require(stored == manifest, "Existing private libraries bind different Debian inputs")
            was_ready = (final / "READY").exists()
            font = _publish_or_verify_font(context, final, font_cache, manifest)
            _ready(final, manifest)
            return {**manifest, "status": "READY", "libraries": str(final),
                    "replayed": was_ready, "recovered": not was_ready, "font": font}
        _empty_or_missing(font_cache, "Private feedback font cache")
        staging = Path(tempfile.mkdtemp(prefix=".debian-libraries-", dir=runtime))
        try:
            for name in PACKAGES:
                subprocess.run(["dpkg-deb", "-x", str(available[name]["path"]), str(staging)], check=True, timeout=60)
            packages = staging / "packages.json"
            packages.write_bytes(_manifest_bytes(manifest))
            packages.chmod(0o600)
            require(not final.exists(), "Foreign private libraries appeared during preparation")
            os.replace(staging, final)
            published_font = _publish_or_verify_font(context, final, font_cache, manifest)
            _ready(final, manifest)
            return {**manifest, "status": "READY", "libraries": str(final), "replayed": False, "font": published_font}
        finally:
            if staging.exists():
                shutil.rmtree(staging)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare",))
    parser.add_argument("--refresh-index", action="store_true",
                        help="Refresh signed Debian indexes only inside the active reservation staging directory")
    args = parser.parse_args(argv)
    try:
        value = prepare_download(managed_context(), refresh_index=args.refresh_index)
        print(json.dumps(value, ensure_ascii=False, sort_keys=True))
        return 0
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        print(json.dumps({"schema": SCHEMA, "status": "FAILED", "stage": "DOWNLOAD_OR_PREPARE",
                          "reason": str(error)[:240]}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
