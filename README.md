# Antigravity Harness

给已安装的 Antigravity 配好代码检索、论文阅读和前端调试工具。两条路径用同一个安装器：

- **免填研究 Key 起步**：先做[安装与体检](#1-安装与体检)，再用 Context7 查一个库的用法，或让 DeepWiki 解释一个公开仓库。首次安装要联网下载工具，这些免 Key 查询也要联网。
- **按需启用 Exa 与 Tavily**：需要按含义找技术资料时选 Exa，查近期网页时选 Tavily。完成同一安装后，按 [API 指南第三节](docs/API_GUIDE.md) 在本机录入所选服务的 Key，不用重装。

想从 Gemini 网页版查看指定项目时，再单独启用 [Gemini Bridge MCP](mcp/gemini-bridge-mcp/README.md)。常规安装不会启动 Bridge、注册 Gemini 应用或开启公网端口。

## 1. 安装与体检

- 准备 Python 3.12+、Node.js 22.13+（带 npm）和 uv：[Python](https://www.python.org/downloads/) / [Node.js](https://nodejs.org/en/download) / [uv](https://docs.astral.sh/uv/getting-started/installation/)。Git 用于版本管理及历史审计，Chrome DevTools 需要本机 Chrome。使用已安装的 Antigravity 和自己的登录。
- 解压到普通目录，在该目录打开终端。预览时不写文件、不联网；确定后去掉预览开关。首次安装会从 npm、PyPI 和 GitHub 下载固定版本，工具装在当前用户目录，不修改全局 PATH。

**Windows PowerShell 5.1+**

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\install.ps1 -DryRun
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\install.ps1
python -B scripts/verify_starter.py
```

**macOS / Linux**

```sh
sh scripts/install.sh --dry-run
sh scripts/install.sh
python3 -B scripts/verify_starter.py
```

已有 MCP、插件、项目和登录文件保留；只添加缺少的推荐入口。修改前备份已有设置文件，原件旁的 `*.starter-*.bak` 也是私有的。Windows 使用当前账户专属 ACL，macOS/Linux 使用文件权限 `0600`。安装需支持本地文件权限的磁盘。纯配置演练用 `-SkipTools -Home <隔离目录>` 或 `--skip-tools --home <隔离目录>`，然后给体检传相同 `--home` 和 `--skip-tools`。先完成安装才能启用尚未安装的本地 MCP。

用户级工具位于 `~/.local/share/agent-harness-starter`。如需终端直接调用开发 CLI，可将其中的 `bin` 和 `npm/fastctx/node_modules/.bin` 加入自己的 PATH。是否覆盖当前系统和 CPU 架构，以安装器或体检报告为准。

体检只读：`verified` 是已通过的本地检查；`preserved` 是保留但未验证的自定义项；`deferred` 是本次跳过的检查；`failed` 会给出修复建议和针对同一 `--home` 的复查命令。体检不联网验证 Key。

## 2. 验证工具能真正用起来

1. 重开 Antigravity，在 MCP 列表检查工具。用 Context7 查一个公开库，或用 OpenAlex 查一篇公开论文。Chrome DevTools 首次可以让它打开空白测试页；不要连到有登录态的日常浏览器。
2. 录入可选研究 Key 时，在系统终端运行 `python -B scripts/configure_api.py`（macOS/Linux 可用 `python3`）；安装时若指定了 `--home`，向导也传同一目录。向导隐藏输入，只有你另行发起实测才会联网。
3. 想要汉化和 5 小时/周额度双环？用 `-Powertools` 或 `--powertools` 加装固定版本，安装器不主动关闭客户端。在插件设置里按需启用双环，保留「自动允许」关闭。四个官方推荐插件列在 `manifest/plugins.json`，从 Antigravity 的插件界面自行选择，不批量启用。可用 `python -B scripts/agy_plugins.py` 检查。

## 3. 维护与转发

- [让现有客户端引导安装](docs/AI_SETUP_PROMPT.md)。安装脚本从本目录读取文件，客户端实际使用安装在 HOME 下的配置、规则、钩子和 23 项技能。已有同名技能只补缺失的随包文件，不覆盖已有文件。Pandoc 技能使用自己的 Word 模板或 Pandoc 默认样式。
- 只转发这份 Starter 源码，不打包 HOME、配置备份、虚拟环境或 Key。转发前运行 `python -B scripts/audit_public_release.py`；它拒绝额外文件、Git 元数据及许可红线。要单独检查本地 Git 仓库的历史与引用，才加 `--scan-git-history`；该模式不能用来批准转发仓库。工具和技能的第三方许可请按随附声明及各上游项目执行。
