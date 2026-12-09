#!/usr/bin/env python3
"""Verify installed structure and credentials without performing network calls."""
import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
from configure_api import print_status, read_keys
from render_starter_configs import client_templates
from starter_common import (HOOK_NAMES, RESEARCH_FILES, ROOT, ConfigError, Layout,
                            json_object, owner_only, setup_failure)


def key_status(layout):
    print_status(read_keys(layout.checked(layout.keys)))


def check_assets(layout, args):
    paths = [layout.agy / f for f in ("mcp_config.json", "skills.json", "hooks.json")]
    mcp, skills, hooks = [json_object(layout.checked(p)) for p in paths]
    for path in [*paths, layout.keys]:
        if not owner_only(layout.checked(path)):
            raise ConfigError(f"Owner-only permissions required: {path.name}")

    entries = mcp.get("mcpServers", {})
    if not isinstance(entries, dict):
        raise ConfigError("Invalid mcpServers")
    for name, normal in client_templates(layout).items():
        entry = entries.get(name)
        if not isinstance(entry, dict):
            raise ConfigError(f"Missing MCP entry: {name}")
        if entry != normal:
            print(f"{name}: existing configuration retained")
            continue
        if not args.skip_tools and "command" in entry and not shutil.which(entry["command"]):
            raise ConfigError(f"MCP launcher missing: {name}")
    print("OK: Antigravity MCP entries")

    if not layout.checked(layout.agy / "rules/agent-harness-starter.md").is_file():
        raise ConfigError("Missing Starter workstyle rules")
    for name, (event, script, _) in HOOK_NAMES.items():
        path = layout.checked(layout.hooks / script)
        if not path.is_file() or not isinstance(hooks.get(name), dict) or event not in hooks[name]:
            raise ConfigError(f"Missing hook entry/file: {name}")
        if not any(str(path) in hook.get("command", "") for group in hooks[name][event] for hook in group.get("hooks", [])):
            raise ConfigError(f"Incorrect hook launcher: {name}")
    for filename in RESEARCH_FILES:
        if not layout.checked(layout.research / filename).is_file():
            raise ConfigError(f"Missing web-research source: {filename}")

    desired = json_object(ROOT / "antigravity/skills.json")["entries"][0]["include_only"]
    if not any(isinstance(entry, dict) and entry.get("path") == layout.shared.as_posix()
               and entry.get("include_only") == desired for entry in skills.get("entries", [])):
        raise ConfigError("Missing Antigravity Starter skill entry")
    for name in desired:
        folder = layout.shared / name
        public = ROOT / "skills" / name
        if not (folder / "SKILL.md").is_file():
            raise ConfigError(f"Missing skill: {name}")
        if (folder / "SKILL.md").read_bytes() == (public / "SKILL.md").read_bytes():
            for resource in public.rglob("*"):
                if resource.is_file() and not (folder / resource.relative_to(public)).is_file():
                    raise ConfigError(f"Missing resource: {name}/{resource.relative_to(public).as_posix()}")
        else:
            print(f"Skill {name}: existing version retained")
    print(f"OK: rules, hooks, research source and {len(desired)} skills")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path)
    parser.add_argument("--skip-tools", action="store_true", help="Verify config/skill deployment only; tools are deferred")
    args = parser.parse_args()
    try:
        layout = Layout(args.home)
        check_assets(layout, args)
        key_status(layout)
        if args.skip_tools:
            print("Tools deferred: run the full installer before launching missing MCP servers.")
        else:
            subprocess.run([sys.executable, "-B", str(ROOT / "scripts/install_tools.py"), "--check",
                            "--home", str(layout.home)], check=True)
        print("PASS: Starter verification")
        return 0
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
        return setup_failure(exc)


if __name__ == "__main__":
    raise SystemExit(main())
