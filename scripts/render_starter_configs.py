#!/usr/bin/env python3
"""Merge Antigravity configuration; optionally install tools and skill files first."""
import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
from starter_common import (HOOK_NAMES, RESEARCH_FILES, ROOT, ConfigError, Layout,
                            json_data, json_object, keys_update_lock, setup_failure, update_file)


def patch_json(path, field, defaults):
    old = json_object(path, {})
    values = old.setdefault(field, type(defaults)())
    if not isinstance(values, type(defaults)):
        raise ConfigError(f"Invalid {field} in {path.name}; original retained")
    if isinstance(defaults, dict):
        for key, value in defaults.items():
            values.setdefault(key, value)
    else:
        for entry in defaults:
            if entry not in values:
                values.append(entry)
    return old


def hook_command(*argv):
    if os.name == "nt":
        if any(set(arg) & set('%!"\r\n') for arg in argv):
            raise ConfigError("Unsupported character in Windows hook command path")
        return " ".join('"' + arg + '"' for arg in argv)
    return shlex.join(argv)


def client_templates(layout):
    values = layout.template_values()

    def render(text):
        return re.sub(r'"\{\{([A-Z0-9_]+)\}\}"', lambda m: json.dumps(values[m[1]], ensure_ascii=False), text)

    agy_mcp = render((ROOT / "antigravity/mcp_config.template.json").read_text("utf-8"))
    return json.loads(agy_mcp)["mcpServers"]


def config_plan(layout):
    agy_mcp = client_templates(layout)
    paths = {name: layout.checked(layout.agy / name) for name in ("mcp_config.json", "skills.json", "hooks.json")}
    entries = json_object(ROOT / "antigravity/skills.json")["entries"]
    entries[0]["path"] = layout.shared.as_posix()
    hooks = {name: {event: [{"hooks": [{"type": "command", "command": hook_command(
        sys.executable, "-B", str(layout.hooks / script), "--home", str(layout.home)), "timeout": timeout}]}]}
             for name, (event, script, timeout) in HOOK_NAMES.items()}
    targets = paths.values()
    originals = {path: path.read_bytes() if path.exists() else None for path in targets}
    old_hooks = json_object(paths["hooks.json"], {})
    for name, value in hooks.items():
        old_hooks.setdefault(name, value)
    desired = {paths["mcp_config.json"]: json_data(patch_json(paths["mcp_config.json"], "mcpServers", agy_mcp)),
               paths["skills.json"]: json_data(patch_json(paths["skills.json"], "entries", entries)),
               paths["hooks.json"]: json_data(old_hooks)}
    return {path: (originals[path], desired[path]) for path in targets}


def deploy(layout):
    for filename in RESEARCH_FILES:
        dst = layout.checked(layout.research / filename)
        update_file(dst, (ROOT / "mcp/web-research-mcp" / filename).read_bytes(), private=True)
    update_file(layout.checked(layout.agy / "rules/agent-harness-starter.md"),
                (ROOT / "antigravity/rules/workstyle.md").read_bytes(), private=True)
    for _, script, _ in HOOK_NAMES.values():
        dst = layout.checked(layout.hooks / script)
        update_file(dst, (ROOT / "antigravity/hooks" / script).read_bytes(), private=True)
    names = json_object(ROOT / "antigravity/skills.json")["entries"][0]["include_only"]
    layout.checked(layout.shared).mkdir(parents=True, exist_ok=True)
    for name in names:
        dest = layout.checked(layout.shared / name)
        if not dest.exists():
            with tempfile.TemporaryDirectory(dir=layout.shared, prefix=".starter-skill-") as temp:
                stage = Path(temp) / name
                shutil.copytree(ROOT / "skills" / name, stage)
                if not os.path.lexists(dest):
                    stage.rename(dest)
                    continue
        for bundled, target in layout.skill_files(name):
            if not target.is_file():
                update_file(target, bundled.read_bytes(), create_only=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--install", action="store_true", help="Install tools and deploy Starter rules, skills and hooks")
    parser.add_argument("--skip-tools", action="store_true")
    parser.add_argument("--powertools", action="store_true", help="Opt in to the pinned localization/quota plugin")
    args = parser.parse_args()
    if args.powertools and not args.install:
        parser.error("--powertools requires --install")
    try:
        layout = Layout(args.home)
        keys = layout.checked(layout.keys)
        configs = config_plan(layout)
        if args.dry_run:
            print("DRY RUN: no network, file writes or client restarts")
        if args.install and not args.skip_tools:
            cmd = [sys.executable, "-B", str(ROOT / "scripts/install_tools.py"), "--home", str(layout.home)]
            if args.dry_run:
                cmd.append("--dry-run")
            subprocess.run(cmd, check=True)
        if args.dry_run:
            for target in (*configs, keys):
                print(f"  would prepare: {target.name}")
            if args.install:
                print("  would deploy rules, hooks, research server source and selected skills")
            if args.powertools:
                print("  would install pinned agy-powertools (no client restart)")
            return 0
        if args.install:
            deploy(layout)
        # Installation may take minutes. Re-read config before merging, without closing the client.
        configs = config_plan(layout)
        for target, (original, data) in configs.items():
            current = target.read_bytes() if target.exists() else None
            if current != original:
                raise ConfigError(f"{target.name} changed during the merge; rerun the installer")
            update_file(target, data, private=True)
        with keys_update_lock(keys):
            update_file(keys, (ROOT / "templates/web-research-keys.example.json").read_bytes(), private=True, create_only=True)
        print("OK: merged Antigravity configuration; existing Key contents retained")
        if args.powertools:
            subprocess.run([sys.executable, "-B", str(ROOT / "scripts/agy_powertools.py"), "install",
                            "--home", str(layout.home)], check=True)
        elif args.install:
            print("Optional: rerun with --powertools for Chinese localization and quota rings; reopen Antigravity when ready.")
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return setup_failure(exc)


if __name__ == "__main__":
    raise SystemExit(main())
