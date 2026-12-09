#!/usr/bin/env python3
"""Opt-in installer for the pinned, verified public Powertools release."""
import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path, PureWindowsPath

sys.dont_write_bytecode = True
from starter_common import ROOT, ConfigError, Layout, backup, json_data, json_object, setup_failure, update_file

NAME = "agy-powertools"
MAX_BYTES = 128 << 20

def version(value):
    if not isinstance(value, str) or not re.fullmatch(r"v?(?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*)){2}", value):
        raise ValueError("Expected a stable version such as v2.18.0")
    return "v" + value.removeprefix("v")


def read_obj(path):
    obj = json.loads(path.read_text("utf-8-sig"))
    if not isinstance(obj, dict):
        raise TypeError(f"Expected a JSON object in {path.name}")
    return obj


def download(url, path, expected):
    sha = hashlib.sha256()
    with urllib.request.urlopen(url, timeout=45) as response, path.open("xb") as out:
        while chunk := response.read(1 << 20):
            if out.tell() + len(chunk) > MAX_BYTES:
                raise ValueError("Release ZIP too large")
            sha.update(chunk)
            out.write(chunk)
    if sha.hexdigest() != expected:
        raise ValueError("Release ZIP integrity check failed")


def extract_package(archive, dest, tag):
    # Work only inside a new, empty stage; reject portable path aliases and links.
    dest.mkdir()
    seen = set()
    with zipfile.ZipFile(archive) as z:
        members = z.infolist()
        if len(members) > 10000 or sum(i.file_size for i in members) > MAX_BYTES:
            raise ValueError("Release ZIP exceeds extraction limits")
        for i in members:
            name = i.filename.rstrip("/")
            parts = name.split("/")
            kind = stat.S_IFMT(i.external_attr >> 16)
            if (any(c in name for c in ("\\", ":", "\x00")) or name.casefold() in seen
                    or any(p in ("", ".", "..") or p.endswith((" ", ".")) or PureWindowsPath(p).is_reserved() for p in parts)
                    or kind not in (0, stat.S_IFREG, stat.S_IFDIR)):
                raise ValueError(f"Unsafe release member: {name!r}")
            seen.add(name.casefold())
        z.extractall(dest)
    roots = [p.parent for p in [dest / "plugin.json", *dest.glob("*/plugin.json")] if p.is_file()]
    if len(roots) != 1 or read_obj(roots[0] / "plugin.json").get("name") != NAME:
        raise ValueError("Expected exactly one agy-powertools plugin")
    root = roots[0]
    if version(read_obj(root / "package.json").get("version")) != tag:
        raise ValueError("Package version does not match the release")
    return root


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("install", "status"))
    parser.add_argument("--home", type=Path)
    args = parser.parse_args()
    try:
        layout = Layout(args.home)
        pin = json_object(ROOT / "manifest/plugins.json")["antigravity"]["recommended_user_plugins"][0]
        receipt = layout.checked(layout.agy / "plugins" / NAME / ".agy-install.json")
        installed = json_object(receipt, {}).get("version")
        if args.command == "status":
            print(f"{NAME}: {version(installed) if installed else 'not installed'}; recommended {pin['tag']}")
            return 0
        node = shutil.which("node")
        if not node:
            raise ConfigError("Install Node.js 22.13 or newer first")
        node_ver = subprocess.check_output([node, "--version"], text=True, timeout=10).strip().lstrip("v")
        if tuple(map(int, node_ver.split(".")[:2])) < (22, 13):
            raise ConfigError("Use Node.js 22.13 or newer")
        cfg = layout.checked(layout.agy / "config.json")
        settings_path = layout.checked(layout.home / ".gemini/antigravity/plugin_data" / NAME / "settings.json")
        settings = json_object(settings_path, {})
        # Set the pinned host's optional-worker switch before loading the plugin.
        settings["external" + "Sub" + "agents"] = False
        settings["includeExternalAcp"] = False
        settings.setdefault("language", "zh-CN")
        settings.setdefault("localizeHostUi", True)
        settings.setdefault("composerQuota", True)
        settings.setdefault("composerQuotaHalo", True)
        if installed and version(installed) == pin["tag"]:
            update_file(settings_path, json_data(settings), private=True)
            print("OK: pinned plugin already installed; preferences are ready")
            return 0
        if installed:
            raise ConfigError("A different Powertools version is already installed; manage it in Antigravity")
        # Limit the child environment to runtime, OS and path information.
        keep = {"path", "pathext", "systemroot", "windir", "temp", "tmp", "tmpdir", "comspec", "lang",
                "lc_all", "lc_ctype", "home", "userprofile", "appdata", "localappdata", "username", "user",
                "programfiles", "programfiles(x86)", "xdg_config_home", "xdg_data_home", "xdg_cache_home"}
        env = {k: v for k, v in os.environ.items() if k.lower() in keep}
        with tempfile.TemporaryDirectory(prefix="starter-powertools-") as t:
            stage = Path(t)
            archive = stage / "release.zip"
            url = pin["repository"] + f"/releases/download/{pin['tag']}/{NAME}-{pin['tag']}.zip"
            download(url, archive, pin["sha256"])
            package = extract_package(archive, stage / "package", pin["tag"])
            update_file(settings_path, json_data(settings), private=True)
            if cfg.exists():
                backup(cfg)
            # Pinned upstream install mode does not close the Antigravity client.
            result = subprocess.run([node, str(package / "scripts/install.mjs"), "--home", str(layout.home)],
                                    cwd=package, env=env, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=120)
            if result.returncode:
                raise ConfigError("Powertools installer failed; check its plugin manager before retrying")
        if version(json_object(receipt).get("version")) != pin["tag"]:
            raise ConfigError("Powertools install receipt does not match its pin")
        print("OK: agy-powertools installed; reopen Antigravity when ready to enable localization and rings")
        return 0
    except (OSError, ValueError, TypeError, zipfile.BadZipFile, subprocess.SubprocessError) as exc:
        return setup_failure(exc)


if __name__ == "__main__":
    raise SystemExit(main())
