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

接下来二选一：为自有域名注册开发者应用走路径 A；只给自己的 Gemini 账号添加远程 MCP 走路径 B。

> **两条路径的红线相同：只代理 MCP 主端口（默认 `127.0.0.1:8765`），绝不代理本机审批端口。** 审批端口由 Bridge 另行分配，只供机主在本机浏览器使用。

## 路径 A：Google Connected Console 自有域名开发者注册

1. 按 [Google Connected Console 开发者指南](https://developers.google.com/connected-apps/gpc/perform-the-steps) 创建应用，选择自己控制的域名并验证所有权。在该域名的 `/.well-known/google-connected-apps` 提供控制台给出的验证文件；无需登录，HTTPS 直接返回 HTTP 200，不重定向，再点击 **Verify domain**。
2. 将 `https://你的已验证域名/mcp` 登记为 MCP 服务地址。在 **Server auth credentials** 中查看并复制 Google 为该应用生成的完整 OAuth 回调 URI。回调是 Google 接收授权结果的地址，不是你的 `/mcp` 地址。
3. 用自有反向代理或绑定该域名的 Cloudflare Named Tunnel 提供 HTTPS，在保留域名验证文件的同时将 Bridge 请求转到主端口。按下方共用步骤启动，再从注册应用的测试入口发起关联。

## 路径 B：Gemini 网页版直接添加 Custom apps

1. 在运行 Bridge 的电脑上打开 Gemini 网页版，进入 `Settings -> Connected Apps -> Custom apps -> Add a custom app`。这是个人账号的添加入口，不以完成路径 A 为前提。若没有入口，先按 [Gemini 官方帮助](https://support.google.com/gemini/answer/17209137?hl=en) 核对账号、地区、活动记录和语言资格。
2. 准备由你管理的公网 HTTPS 入口，并从 Google 提供的应用信息确认**该连接的精确回调 URI**。官方帮助中的 MCP 地址输入框不是回调来源；若拿不到可信的完整回调，停在本机自检，或改走路径 A。不要猜测路径、使用通配符或放宽回调校验。
3. 按下方步骤启动后，在 **Add a custom app** 填入 `https://你的公网域名/mcp`，点击 **Next**。Bridge 支持动态客户端注册；不需要在这里填写研究 Key 或本机审批 PIN。

临时连通性测试可用已启用的 [Tailscale Funnel](https://tailscale.com/docs/reference/tailscale-cli/funnel)（`tailscale funnel 8765`），或 [Cloudflare Quick Tunnel](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/)（`cloudflared tunnel --url http://127.0.0.1:8765`）。随机 `trycloudflare.com` 等子域不能代替路径 A 的域名所有权验证；地址变化时需更新配置并重新关联。

## 共用步骤：启动、在本机审批、读取样例

1. 停止第 1 节的本机测试实例。把选定路径的 HTTPS 站点地址（不加 `/mcp`）和 Google 为本应用提供的完整回调分别传给 Bridge：

```powershell
python -B scripts/gemini_bridge.py start --root $Workspace --public-url 'https://你的公网域名' --redirect-uri '该应用的完整 OAuth 回调 URI'
```

2. 从所选入口发起授权，在**运行 Bridge 的同一台电脑**点击 **Open local approval**。核对浏览器地址和终端显示的 `127.0.0.1` 审批地址，只在本机审批页输入一次性 PIN，不要把 PIN 发到 Gemini 对话里。
3. 在 Gemini 选中该连接，先测试 `list_files`，再读取样例文件。Git 工具需要本机已装 Git；转接 OpenAlex、Exa、Tavily 或 Context7 前需先完成 Starter 主安装，并按 [API 指南](../../docs/API_GUIDE.md) 配置所需 Key（检索时只发公开查询）。

## 排错、停用与跨端接力

- **授权失败**：检查 `--public-url` 是否与 HTTPS 入口一致、`--redirect-uri` 是否逐字匹配所选路径的回调，确认隧道只转发主端口，且审批页在同一台电脑打开。OAuth 授权仅驻留当前进程内存，重启 Bridge 后需重新关联。
- **结束使用**：先在 Gemini 设置中移除连接，再停止本机 Bridge（`Ctrl+C`）并关闭 Tailscale Funnel / `cloudflared`。
- **与 Antigravity 接力**：想把阶段进度交给 Gemini 客户端审阅时，可在获准目录里放一份经过人工检查的 `TASK_STATE.md` 摘要，让 Gemini 用 `read_file` 读取。不要放入凭据、私人聊天原文或未授权资料；文件名黑名单和凭据脱敏不能替代最小目录授权原则。
