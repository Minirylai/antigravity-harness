#!/usr/bin/env python3
"""Install pinned tools into the chosen home, without global npm/uv writes."""
import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path, PureWindowsPath

sys.dont_write_bytecode = True
from starter_common import ConfigError, Layout, json_data, json_object, setup_failure, update_file

def member_name(path):
    # Treat both separators as separators even when reading a Windows zip on Linux.
    path = PureWindowsPath(path)
    if path.anchor or ".." in path.parts:
        raise ValueError(f"Unsafe archive path: {path}")
    return path.name


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def stage_release(url, names, stage, expected_sha256=None):
    """Validate the pin before I/O. With no staging directory, check metadata only."""
    if not (isinstance(expected_sha256, str) and len(expected_sha256) == 64
            and all(c in "0123456789abcdefABCDEF" for c in expected_sha256)):
        raise ValueError(f"Missing or invalid SHA-256 for {url}: expected 64 hex digits")
    if stage is None:
        return
    archive = stage / "download"
    request = urllib.request.Request(url, headers={"User-Agent": "agent-harness/2"})
    with urllib.request.urlopen(request, timeout=60) as src, archive.open("wb") as dst:
        shutil.copyfileobj(src, dst)
    actual = sha256_file(archive)
    if actual != expected_sha256.lower():
        raise ValueError(
            f"SHA-256 mismatch for {url}: expected {expected_sha256.lower()}, got {actual}"
        )

    # Never extract a directory tree. Copy only regular files on the allowlist.
    def copy_member(name, stream):
        with stream, (stage / name).open("xb") as dst:
            shutil.copyfileobj(stream, dst)

    if url.endswith(".tar.gz"):
        with tarfile.open(archive, "r:gz") as tar:
            for entry in tar:
                name = member_name(entry.name)
                if name in names and entry.isfile():
                    copy_member(name, tar.extractfile(entry))
    elif url.endswith(".zip"):
        with zipfile.ZipFile(archive) as bundle:
            for entry in bundle.infolist():
                name = member_name(entry.filename)
                is_unix_symlink = (
                    entry.create_system == 3
                    and ((entry.external_attr >> 16) & 0o170000) == 0o120000
                )
                if name in names and not entry.is_dir() and not is_unix_symlink:
                    copy_member(name, bundle.open(entry))
    else:
        (name,) = names
        archive.rename(stage / name)
    for name in names:
        if not (stage / name).is_file() or not (stage / name).stat().st_size:
            raise ValueError(f"Release did not contain {name}: {url}")


def local_env(layout):
    keep = {"path", "pathext", "systemroot", "windir", "temp", "tmp", "tmpdir", "comspec",
            "lang", "lc_all", "lc_ctype", "appdata", "localappdata", "username", "user",
            "programfiles", "programfiles(x86)", "http_proxy", "https_proxy", "no_proxy",
            "ssl_cert_file", "node_extra_ca_certs"}
    env = {k: v for k, v in os.environ.items() if k.lower() in keep}
    # Isolate installer state; don't let workspace-local package config select destinations.
    env.update(HOME=str(layout.home), USERPROFILE=str(layout.home),
               UV_TOOL_DIR=str(layout.data / "uv/tools"), UV_TOOL_BIN_DIR=str(layout.bin),
               UV_CACHE_DIR=str(layout.data / "uv/cache"), UV_NO_PYTHON_DOWNLOADS="1",
               NPM_CONFIG_CACHE=str(layout.data / "npm-cache"))
    return env


def node_at_least(node, minimum):
    if not node:
        return False
    try:
        output = subprocess.check_output([node, "--version"], text=True, stderr=subprocess.DEVNULL, timeout=10)
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return False
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)(-[\w.-]+)?(?:\+[\w.-]+)?", output.strip())
    if not match:
        return False
    version = tuple(map(int, match.group(1, 2, 3)))
    return version > minimum or (version == minimum and not match[4])


def prerequisites(items, npm, uv):
    for item in items:
        name = item["name"]
        if name == "node":
            yield "node >= 22.13.0", node_at_least(shutil.which(name), (22, 13, 0)), False
            yield "npm", npm, False
        elif name == "python":
            yield "python >= 3.12", sys.version_info >= (3, 12), False
        else:
            yield name, uv if name == "uv" else shutil.which(name), item.get("optional", False)


def release_receipt(binaries, version, archive_sha256):
    return {"version": version, "archive_sha256": archive_sha256,
            "files": {p.name: sha256_file(p) for p in binaries}}


def release_ready(receipt, binaries, version, archive_sha256):
    try:
        saved = json_object(receipt, {})
    except ConfigError:
        return False
    return (bool(saved) and all(p.is_file() for p in binaries)
            and saved == release_receipt(binaries, version, archive_sha256)
            and all(p.stat().st_size > 0 and os.access(p, os.X_OK) for p in binaries))


def process(layout, args):
    plan = layout.tools
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    uv = shutil.which("uv")
    env = local_env(layout)
    issues = []

    def run(label, *argv):
        print(f"{'DRY RUN' if args.dry_run else 'INSTALL'}: {label}", flush=True)
        if not args.dry_run:
            layout.checked(layout.data).mkdir(parents=True, exist_ok=True)
            try:
                subprocess.run(list(map(str, argv)), cwd=layout.data, env=env,
                               check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300)
            except (OSError, subprocess.SubprocessError):
                raise ConfigError(f"{label}: tool command failed; check the package manager, registry access and permissions") from None

    def state(label, ready, failure="MISSING"):
        if args.check:
            print(f"{'OK' if ready else failure}: {label}")
            if not ready:
                issues.append(label)
        return ready or args.check

    if not args.dry_run:
        for label, ready, optional in prerequisites(plan["prerequisites"], npm, uv):
            if optional and not ready:
                if args.check:
                    print(f"Optional: {label} not found")
            elif not state(label, ready, failure="FAIL"):
                raise ConfigError(f"Prerequisite not met: {label}")

    for group in ("npm_global", "npm_prefix_mcps"):
        for item in plan[group]:
            pkg = item["package"]
            version = item["source_version"]
            prefix = layout.checked(layout.npm_prefix(item))
            entry = layout.npm_entry(item)
            package = prefix / "node_modules" / pkg / "package.json"
            ready = entry.is_file() and package.is_file() and json.loads(package.read_text("utf-8")).get("version") == version
            if not state(f"{pkg}@{version}", ready):
                run(f"{pkg}@{version}", npm or "npm", "install", "--prefix", prefix, "--save-exact",
                    "--ignore-scripts", "--no-audit", "--no-fund", f"{pkg}@{version}")
                if not args.dry_run and (not entry.is_file() or json.loads(package.read_text("utf-8")).get("version") != version):
                    raise ConfigError(f"Pinned npm entry missing after installation: {pkg}")

    for item in plan["uv_tools"]:
        pkg, version = item["package"], item["source_version"]
        binaries = [layout.checked(layout.executable(name)) for name in item["binaries"]]
        receipt = layout.data / "uv/tools" / pkg / "uv-receipt.toml"
        # uv receipts track the spec used to install each tool (including pins).
        ready = all(p.is_file() for p in binaries) and receipt.is_file() and f"=={version}" in receipt.read_text("utf-8")
        if not state(f"{pkg}=={version}", ready):
            run(f"{pkg}=={version}", uv or "uv", "--no-config", "tool", "install", "--force", "--python", sys.executable, f"{pkg}=={version}")
            if not args.dry_run and not all(p.is_file() for p in binaries):
                raise ConfigError(f"Missing entry point after installation: {pkg}")

    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine().lower(), platform.machine().lower())
    os_name = platform.system().lower()
    platform_key = f"{os_name}/{arch}"
    for item in plan["github_binaries"]:
        name, version = item["name"], item["version"]
        url = item["assets"].get(platform_key)
        if not url:
            print(f"Optional on this OS/architecture: {name} has no pinned asset for {platform_key}")
            continue
        expected = item.get("sha256", {}).get(platform_key)
        if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise ConfigError(f"Missing pinned release checksum: {name} ({platform_key})")
        binaries = [layout.checked(layout.executable(n)) for n in item["binaries"]]
        receipt = layout.checked(layout.bin / f"{name}.receipt.json")
        ready = release_ready(receipt, binaries, version, expected)
        if state(f"{name}@{version}", ready, failure="FAIL"):
            continue
        print(f"{'DRY RUN' if args.dry_run else 'INSTALL'}: {name}@{version}", flush=True)
        if not args.dry_run:
            layout.bin.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=layout.bin, prefix=".tool-") as temp:
                stage = Path(temp)
                try:
                    stage_release(url, [p.name for p in binaries], stage, expected)
                except (ValueError, tarfile.TarError, zipfile.BadZipFile):
                    raise ConfigError(f"{name}@{version}: release archive failed checksum or content verification") from None
                staged = [stage / p.name for p in binaries]
                record = release_receipt(staged, version, expected)
                for source, dest in zip(staged, binaries, strict=True):
                    source.chmod(0o755)
                    source.replace(dest)
                update_file(receipt, json_data(record))

    research = plan["custom_local_mcps"][0]
    venv = layout.checked(layout.research / ".venv")
    python = layout.research_python

    def research_ready():
        if not python.is_file():
            return False
        return subprocess.run([python, "-IB", "-c", "import anyio, httpx; from mcp.server.mcpserver import MCPServer"],
                              env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30).returncode == 0

    if not state("web-research-mcp runtime", False if args.dry_run else research_ready()):
        if not python.is_file():
            run("web-research-mcp venv", uv or "uv", "--no-config", "venv", "--python", sys.executable, venv)
        run("web-research-mcp dependencies", uv or "uv", "--no-config", "pip", "install", "--python", python, *research["dependencies"])
        if not args.dry_run and not research_ready():
            raise ConfigError("web-research-mcp dependencies did not import")
    if args.check:
        print("DeepWiki: remote; live availability not tested")
    return int(bool(issues))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path)
    cmd = parser.add_mutually_exclusive_group()
    cmd.add_argument("--dry-run", action="store_true")
    cmd.add_argument("--check", action="store_true")
    args = parser.parse_args()
    try:
        return process(Layout(args.home), args)
    except (OSError, ValueError, tarfile.TarError, zipfile.BadZipFile, subprocess.SubprocessError) as exc:
        return setup_failure(exc)


if __name__ == "__main__":
    raise SystemExit(main())
