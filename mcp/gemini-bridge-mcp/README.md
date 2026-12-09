# 可选：把指定项目接到 Gemini 官方客户端

Antigravity 单独可用，不需要这一节。当你希望在 **Gemini 官方网页版 / App** 里也能只读查看本机某个指定项目、使用本发行包里的 23 项技能，或用 Gemini 客户端独立额度做规划与代码审阅时，再按本指南手动启用 Gemini Bridge。

**安全边界**：公开版 Gemini Bridge 默认只开放**只读**能力（查看获准目录文件、Git 状态、项目内自愿放入的 `TASK_STATE.md`、本发行包技能以及已装好的公开只读研究 MCP）。它不提供工作区写入、不提供 Shell 命令执行、也不扫描全机历史或记忆索引。

## 1. 先在本机环回自检

需要 Python 3.12+；Bridge 主服务只使用 Python 标准库。先准备一个普通测试目录，只放一份可公开分享的样例文件（不要选家目录、磁盘根目录、符号链接或含敏感凭据的目录）。在 Antigravity Harness 根目录执行：

```powershell
$Workspace = 'D:\Projects\demo'
python -B scripts/gemini_bridge.py verify-security --root $Workspace
python -B scripts/gemini_bridge.py start --root $Workspace
```

macOS / Linux 把 `python` 换成 `python3`，把 `$Workspace` 换成带引号的绝对路径。另开终端运行 `python -B scripts/gemini_bridge.py status`，看到 `"running": true` 即表示本机环回监听 `127.0.0.1:8765` 就绪；在启动终端按 `Ctrl+C` 停止。端口被占用时在 `start` 和 `status` 传同一个 `--port`。

## 2. 准备 HTTPS 公网入口

Gemini 的远程 MCP 需要公网 HTTPS。正式通过 [Google Connected Console 接入](https://developers.google.com/connected-apps/gpc/perform-the-steps) 时，先选自己控制的域名并验证所有权，再把主端口转发到已验证域名。按控制台指引，在该域名的 `/.well-known/google-connected-apps` 提供验证文件，确保它经 HTTPS 直接返回 200，不重定向。验证成功后可用自有反向代理或绑定该域名的 Cloudflare Named Tunnel。

> **关键红线**：启动 Bridge 时终端会显示两个本机端口，一个是 **MCP 主端口（默认 `8765`）**，另一个是**本机审批专用端口**。**只允许代理主端口 `8765`，绝对不要把审批端口暴露到公网！**

以下命令只用于临时检查 HTTPS 连通性。随机 `trycloudflare.com`、公共 `ts.net` 等子域通常不具备单独通过域名验证的条件，不要当作正式接入地址。

### 临时检查 A：Tailscale Funnel

1. 按 [Tailscale 官网](https://tailscale.com/download) 安装并登录 Tailscale，在管理后台为本机开启 MagicDNS 与 Funnel 权限。
2. 在新终端把本机 `8765` 端口映射到你的 `*.ts.net` HTTPS 地址：

```sh
tailscale funnel 8765
```

3. 终端会输出类似 `https://<你的主机>.<你的tailnet>.ts.net` 的公网 HTTPS 域名；不用时按 `Ctrl+C` 或运行 `tailscale funnel reset` 关闭。

### 临时检查 B：Cloudflare Quick Tunnel（`cloudflared`）

1. 按 [Cloudflare Tunnel 文档](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/) 安装 `cloudflared`。
2. 临时测试可使用 Quick Tunnel 指向本机主端口：

```sh
cloudflared tunnel --url http://127.0.0.1:8765
```

3. 终端会输出 `https://<随机子域>.trycloudflare.com`；不用时按 `Ctrl+C` 立即停止。

## 3. 确认 Gemini 账户资格并完成关联

先阅读 [Gemini 自定义连接应用资格和步骤](https://support.google.com/gemini/answer/17209137?hl=en)。如果账号设置里看不到 Custom apps 入口，先检查地区、账户类型、活动记录和界面语言；暂不支持就直接单用 Antigravity。

1. 完成域名验证后，在 Google Connected Console 的访问凭据设置中确认该应用的**完整 OAuth 回调 URI**。不要按域名猜测路径，也不要使用通配符。
2. 停止第 1 节的纯本机测试实例，带上你的公网 HTTPS 地址和精确回调重新启动 Bridge：

```powershell
python -B scripts/gemini_bridge.py start --root $Workspace --public-url 'https://你的已验证域名' --redirect-uri '粘贴该应用的完整回调 URI'
```

3. 在运行 Bridge 的**同一台电脑**打开 Gemini 网页版，进入 `Settings -> Connected Apps -> Custom apps`，填写远程 MCP 地址 `https://你的已验证域名/mcp`。
4. 授权页点击 **Open local approval**，确认浏览器打开的是终端提示的本机 `127.0.0.1` 审批地址，输入终端打印的一次性 PIN 并提交。**只在本机审批页输入 PIN，绝不要把 PIN 发到 Gemini 对话里。**
5. 关联成功后，在对话中选中该连接，先测试 `list_files`，再读取样例文件。Git 工具需要本机已装 Git；转接 OpenAlex、Exa、Tavily 或 Context7 前需先完成 Starter 主安装，并按 [API 指南](../../docs/API_GUIDE.md) 配置所需 Key（检索时只发公开查询）。

## 4. 排错、停用与跨端接力

- **授权失败**：检查 `--public-url`、精确 `--redirect-uri` 是否与 Google 控制台完全一致，确认隧道转发的是 `8765` 主端口，且审批页在同一台电脑打开。OAuth 授权仅驻留当前进程内存，重启 Bridge 后需重新关联。
- **结束使用**：先在 Gemini 设置中移除连接，再停止本机 Bridge（`Ctrl+C`）并关闭 Tailscale Funnel / `cloudflared`。
- **与 Antigravity 接力**：想把阶段进度交给 Gemini 客户端审阅时，可在获准目录里放一份经过人工检查的 `TASK_STATE.md` 摘要，让 Gemini 用 `read_file` 读取。不要放入凭据、私人聊天原文或未授权资料；文件名黑名单和凭据脱敏不能替代最小目录授权原则。
