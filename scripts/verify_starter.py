#!/usr/bin/env python3
"""Check local installation files, tools and key settings without making network calls."""
import argparse
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
from configure_api import print_status, read_keys
from render_starter_configs import client_templates
from starter_common import (HOOK_NAMES, RESEARCH_FILES, ROOT, ConfigError, Layout,
                            json_object, owner_only)


def key_status(layout):
    data = read_keys(layout.checked(layout.keys))
    print("[verified] 已验：本地研究 Key 配置格式正确。以下只报已填数量，未联网试 Key。")
    print_status(data)


def check_assets(layout, args):
    paths = [layout.agy / f for f in ("mcp_config.json", "skills.json", "hooks.json")]
    mcp, skills, hooks = [json_object(layout.checked(p)) for p in paths]
    for path in [*paths, layout.keys]:
        if not owner_only(layout.checked(path)):
            raise ConfigError(f"Owner-only permissions required: {path.name}")

    entries = mcp.get("mcpServers", {})
    if not isinstance(entries, dict):
        raise ConfigError("Invalid mcpServers")
    matched = 0
    for name, normal in client_templates(layout).items():
        entry = entries.get(name)
        if not isinstance(entry, dict):
            raise ConfigError(f"Missing MCP entry: {name}")
        if entry != normal:
            print(f"[preserved] 保留未验：MCP {name} 使用已有配置，启动命令和连接请在 Antigravity 中确认。")
            continue
        if not args.skip_tools and "command" in entry and not shutil.which(entry["command"]):
            raise ConfigError(f"MCP launcher missing: {name}")
        matched += 1
    print(f"[verified] 已验：配置和 Key 文件权限通过检查，{matched} 个 MCP 入口与模板相符。")

    if not layout.checked(layout.agy / "rules/agent-harness-starter.md").is_file():
        raise ConfigError("Missing Starter workstyle rules")
    for name, (event, script, _) in HOOK_NAMES.items():
        path = layout.checked(layout.hooks / script)
        if not path.is_file() or not isinstance(hooks.get(name), dict) or event not in hooks[name]:
            raise ConfigError(f"Missing hook entry/file: {name}")
        if not any(str(path) in hook.get("command", "") for group in hooks[name][event] if isinstance(group, dict)
                   for hook in group.get("hooks", []) if isinstance(hook, dict)):
            raise ConfigError(f"Incorrect hook launcher: {name}")
    for filename in RESEARCH_FILES:
        if not layout.checked(layout.research / filename).is_file():
            raise ConfigError(f"Missing web-research source: {filename}")

    desired = json_object(ROOT / "antigravity/skills.json")["entries"][0]["include_only"]
    if not any(isinstance(entry, dict) and entry.get("path") == layout.shared.as_posix()
               and entry.get("include_only") == desired for entry in skills.get("entries", [])):
        raise ConfigError("Missing Antigravity Starter skill entry")
    matched = 0
    for name in desired:
        for _, target in layout.skill_files(name):
            if not target.is_file():
                raise ConfigError(f"Missing resource: {target.relative_to(layout.shared).as_posix()}")
        if (layout.shared / name / "SKILL.md").read_bytes() == (ROOT / "skills" / name / "SKILL.md").read_bytes():
            matched += 1
        else:
            print(f"[preserved] 保留未验：技能 {name} 使用已有版本，随包文件均在，内容请自行核对。")
    print(f"[verified] 已验：规则文件、钩子入口与脚本、研究服务源文件齐全；"
          f"{matched} 个技能的 SKILL.md 与模板一致且配套文件齐全。")


def next_commands(home, *, install, skip_tools=False, file=None):
    # Copyable from PowerShell or a POSIX shell, including when the home contains spaces.
    if os.name == "nt":
        def quote(value):
            return "'" + str(value).replace("'", "''") + "'"
        python = "& " + quote(sys.executable)
        installer = r"powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\install.ps1"
    else:
        quote = shlex.quote
        python = quote(sys.executable)
        installer = "sh scripts/install.sh"
    options = "--home " + quote(str(home)) + (" --skip-tools" if skip_tools else "")
    if install:
        print(f"  {installer} {options}", file=file)
    print(f"  {python} -B scripts/verify_starter.py {options}", file=file)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path)
    parser.add_argument("--skip-tools", action="store_true", help="Verify config/skill deployment only; tools are deferred")
    args = parser.parse_args()
    home = args.home or Path.home()
    repair = "如有链接、路径类型、格式或权限冲突，请先手动处理；缺少文件或入口时重跑同一安装器。同名技能只补缺失的随包文件，保留已有文件。"
    install = True
    try:
        layout = Layout(home)
        home = layout.home
        check_assets(layout, args)
        repair = "请对照 templates/web-research-keys.example.json 在本机修正 keys.json，保留自己的 Key，然后复查。"
        install = False
        key_status(layout)
        if args.skip_tools:
            print("[deferred] 延后：--skip-tools 跳过工具与默认 MCP 启动命令检查。")
            print("下一步：准备好联网安装工具时，在 Starter 根目录运行以下命令，再做完整体检：")
            next_commands(home, install=True)
        else:
            repair = "请先按 README 满足前置版本要求，再用同一安装器修复缺失或校验失败的工具并复查。"
            install = True
            result = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/install_tools.py"), "--check",
                                     "--home", str(home)])
            if result.returncode:
                raise ConfigError("Local tool checks failed")
            print("[verified] 已验：本地工具检查通过，远端服务可用性未测试。")
        print("PASS: Starter verification (requested local checks)")
        return 0
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
        reason = str(exc) if isinstance(exc, ConfigError) else type(exc).__name__
        if isinstance(exc, FileNotFoundError) and exc.filename:
            reason = f"Missing file: {Path(exc.filename).name}"
        print(f"[failed] 失败：{reason}", file=sys.stderr)
        print(f"下一步：{repair} 在 Starter 根目录运行：", file=sys.stderr)
        next_commands(home, install=install, skip_tools=args.skip_tools, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
