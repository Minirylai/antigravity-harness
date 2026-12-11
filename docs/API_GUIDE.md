# API 作用详解与手把手配置教程

Antigravity 自带的大模型很强，但它有三个天然边界：知识有时间截止、无法直接检索最新论文和第三方库实时文档、也看不到你本机未打开的网页与复杂文档。下面这套 MCP 工具和 API 就是给它装上「联网眼睛、学术数据库、官方文档直连与文档解析器」。

**核心原则**：先用完备的**免 Key 开箱组**跑通工作流，再根据你的真实任务按需申请免费或低成本的 API Key。

## 一、按任务选 API 速查表

| 你要做什么 | 推荐工具 / API | 是否需要 API Key |
|---|---|---|
| 查第三方库最新用法与精确签名（React、PyTorch、FastAPI 等） | **Context7** | 免 Key 可用（可填免费 Key 提额） |
| 读任意公开 GitHub 开源仓库的架构与源码入口 | **DeepWiki** | 免 Key |
| 搜学术论文、核对 DOI、找开源 PDF 全文与引用 | **OpenAlex** | 免 Key 可用（强烈建议领免费 Key 提额） |
| 找深度技术文章、同类开源项目和一手出处（语义搜索） | **Exa** | 需申请 Key（有免费试用额度） |
| 查最新新闻、版本发布公告与实时网页信息 | **Tavily** | 需申请 Key（每月有免费额度） |
| 临时匿名抓取公开网页正文（无 Exa/Tavily Key 时备选） | **Jina Reader** | 免 Key（默认关闭，需手动开启） |
| 调试网页排版、截图、控制台报错、网络请求与性能 | **Chrome DevTools MCP** | 免 Key（需本机 Chrome） |
| 把本地 Word、PDF、PPT、Excel 转成 Markdown 给 AI 读 | **MarkItDown** | 免 Key（纯本地） |
| 按符号语义精读本地大仓库、找定义与引用 | **Serena** | 免 Key（纯本地） |
| 按目录、文件名和行号快速检索本地项目内容 | **FastCtx** | 免 Key（纯本地） |
| 遇到扫描版 PDF、跨栏公式与复杂学术表格 | **MinerU API**（进阶按需） | 需申请 Token |
| 写脚本直接调用 Gemini 多模态/长文本/音视频能力 | **Google Gemini API**（进阶按需） | 需申请 Key |
| 需要极速低延迟开源模型推理或 Whisper 语音转写 | **Groq API**（进阶按需） | 需申请 Key |
| 给文档、演示站或工具脚本提供免费图片外链 CDN | **Cloudinary**（进阶按需） | 需注册配置 |

---

## 二、免 Key 开箱组（安装后立即可用）

这一组在运行安装脚本后即可直接使用，不需要注册任何付费账号：

1. **[OpenAlex](https://help.openalex.org/api/authentication/)（学术论文与引文库）**
   - **作用**：按关键词、作者、机构、年份或 DOI 检索海量开放学术论文，返回元数据、引用数与开放获取链接，用来核实参考文献真伪、避免 AI 编造引用。
   - **边界**：匿名请求可用但速率限额较低；经常读论文建议按第三节免费领取 `openalex_api_key`。
2. **[DeepWiki](https://docs.devin.ai/work-with-devin/deepwiki)（公开 GitHub 仓库速读）**
   - **作用**：快速读取公开 GitHub 项目的目录结构、架构文档与模块问答，适合调研开源轮子或接手新仓库前摸底。
   - **边界**：仅覆盖公开仓库；最终写代码引用具体 API 时仍建议核对当前分支源码。
3. **[Context7](https://context7.com/docs/overview)（第三方库实时官方文档）**
   - **作用**：先定位库 ID，再拉取指定版本的官方文档片段与代码示例，彻底解决大模型靠记忆写出过期 API 的问题。
   - **边界**：免 Key 模式有公共速率限制；高频使用可按第三节配置免费 API Key 提速。
4. **[Chrome DevTools MCP 入门指南](https://developer.chrome.com/docs/devtools/agents/get-started)（浏览器真实调试与视觉验收）**：[官方仓库](https://github.com/ChromeDevTools/chrome-devtools-mcp)
   - **作用**：让 AI 控制独立测试浏览器打开本机或公开页面，检查实际渲染、控制台报错、网络请求、响应式布局和核心性能指标（LCP/CLS 等）。
   - **边界**：需要本机已安装 Chrome；不要连接到存有日常账号登录态的个人浏览器配置。
5. **[MarkItDown](https://github.com/microsoft/markitdown)（本地办公文档转 Markdown）**
   - **作用**：在本地把 `.docx`、`.pptx`、`.xlsx`、普通文本型 `.pdf` 转换成干净的 Markdown 交给 AI 阅读。
   - **边界**：纯本地执行、不上传隐私文档；但遇到纯图片扫描件或复杂跨栏公式时保真度有限，此时可参考第五节 MinerU。
6. **[Serena](https://oraios.github.io/serena/) 与 FastCtx（本地代码语义检索）**
   - **作用**：Serena 基于语言服务器做符号级定位（查找类/函数定义与全部引用），FastCtx 按目录与行号精准切片读文件，减少整文件塞入上下文造成的额度浪费。

---

## 三、核心联网与文档提额 API（手把手申请与配置）

想让 Antigravity 具备强大的全网深度检索和实时查资料能力，建议从 **Exa** 和 **Tavily** 中至少选一家，常做科研再顺手领一个免费的 **OpenAlex Key**。

### 第 1 步：去官网领你自己的 Key

| API 服务 | 它最擅长什么 | 官方申请步骤（免费额度以官网账户页为准） |
|---|---|---|
| **Exa** | **语义深搜**：擅长按含义找高质量技术博客、GitHub 项目、论文解读和一手出处，比传统关键词搜索更适合 AI 调研。 | 打开 [Exa 控制台](https://dashboard.exa.ai/) -> 注册/登录 -> 进入 `API Keys` -> 点击新建 Key 并复制。文档见 [Exa Search Quickstart](https://exa.ai/docs/search/quickstart)。 |
| **Tavily** | **实时联网搜索**：擅长查近期新闻、软件最新版本发布公告、实时文档变更和一般网页问答，返回结果直接面向 AI 优化。 | 打开 [Tavily 控制台](https://app.tavily.com/) -> 注册/登录 -> 在 Dashboard 的 `API Keys` 复制或新建 Key。文档见 [Tavily Search Docs](https://docs.tavily.com/documentation/api-reference/endpoint/search)。 |
| **OpenAlex** | **论文检索提额**：和免 Key 版查同一座学术库，但绑定免费 Key 后享受更稳定的配额和速率，适合批量文献核查。 | 注册 [OpenAlex](https://openalex.org/) -> 完成邮箱验证 -> 打开 [Settings / API Key](https://openalex.org/settings/api) 点击 Copy。详见 [OpenAlex 认证指南](https://help.openalex.org/api/authentication/)。 |
| **Context7**（可选） | **文档查询提额**：解除公共匿名速率限制，高频查 React/Python/Next.js 等库文档时更稳。 | 打开 [Context7 官网](https://context7.com/) 登录 -> 在 Dashboard 生成 API Key。 |

> **不要混填凭据**：Antigravity 客户端登录态、Google OAuth 回调地址、以及这里的研究 API Key 是三套完全独立的凭据，各自放回各自位置即可。

### 第 2 步：在本机终端安全录入（推荐用交互向导）

先在 Starter 根目录打开系统终端，运行配置向导：

- Windows：`python -B scripts/configure_api.py`
- macOS / Linux：`python3 -B scripts/configure_api.py`

按屏幕提示操作：

1. 输入编号选择服务：`1`（Exa）、`2`（Tavily）或 `3`（OpenAlex）。
2. 首次录入选 `a`（add），粘贴你刚复制的 Key 后按 Enter。**终端输入过程不会显示明文字符，这是正常防偷窥保护。** 看到 `Saved local credentials` 即保存成功。
3. 更换或清空旧 Key 可选 `r`（replace all）或 `c`（clear），输入 `YES` 确认；直接回车退出不会改动文件。Exa 和 Tavily 各支持填入 1 到 4 个 Key（轮换均衡，同一账户多建 Key 不一定增加总额度）。
4. 随时运行 `python -B scripts/configure_api.py --status` 或 `python -B scripts/verify_starter.py` 查看已填数量（两个命令均只报数量、不回显明文 Key、不联网）。

**配置文件放哪里？**
- 向导会把密钥保存在用户主目录的 **`~/.config/web-research-mcp/keys.json`**（Windows 位于 `%USERPROFILE%\.config\web-research-mcp\keys.json`），完全位于本仓库目录之外。
- 若需手动编辑，对照 [空白模板](../templates/web-research-keys.example.json)：Exa 填 `exa_keys` 字符串数组，Tavily 填 `tavily_keys` 字符串数组，OpenAlex 填 `openalex_api_key` 字符串，不用的留空即可。
- **可选 Context7 Key 填哪里？**：如需为 Context7 提速，打开 Antigravity 的 MCP 配置文件（`~/.gemini/config/mcp_config.json`），在 `mcpServers.context7` 下补充 `"env": { "CONTEXT7_API_KEY": "你的Key" }`，保存后重启 Antigravity 即可（同样不要把该文件发给别人）。

### 第 3 步：验收连通性与查看剩余额度

1. 重启 Antigravity 或刷新 MCP 列表。
2. 先在对话里让 AI 跑一条公开查询（例如用 `openalex_search` 搜一篇已知论文，或用 `tavily_search` 查 Python 最新版本）。
3. 想在终端直接诊断 Key 是否有效以及查询 Tavily 剩余额度，运行安装好的研究 MCP 检查命令（会发起真实网络请求）：

```sh
research="$HOME/.local/share/agent-harness-starter/web-research-mcp"
"$research/.venv/bin/python" -B "$research/server.py" --check-usage
```

```powershell
$Research = "$HOME/.local/share/agent-harness-starter/web-research-mcp"
& "$Research/.venv/Scripts/python.exe" -B "$Research/server.py" --check-usage
```

- 默认会联网检查 Tavily（如已填）和 OpenAlex，对 Exa 只检查是否已填；仅在愿意消耗一次 Exa 额度做实测时追加 `--test-exa`。
- 常见排查：`401/403` 先检查 Key 是否抄漏、OpenAlex 是否完成邮箱验证；`429` 到对应服务商控制台看额度与限速；配置无误仍连不上则检查终端代理/网络。

---

## 四、可选网页提取回退：Jina Reader（默认关闭）

当你想让 `exa_contents` / `tavily_extract` 在未填 Exa/Tavily Key 或提取失败时，临时借助 [Jina Reader](https://jina.ai/reader/) 匿名读取公开网页正文，可以手动开启：

- 在 Antigravity 的 `mcp_config.json` 中，找到 `mcpServers.web-research.env`，新增 `"WEB_RESEARCH_ALLOW_JINA_FALLBACK": "1"`，然后重启该 MCP；删掉该变量即可随时关闭。
- **安全边界**：开启后也**只接受无查询串的公开公网 URL**（任何带 `?` 查询参数的链接，即便只是 `?page=2`，都会被直接拦截，防止把未知 token/票据转发给第三方）；带账号凭据或解析到内网地址的主机同样会被拒绝。Jina 不能替代搜索，严禁向任何外部网页提取服务提交内网地址、私人分享链接或未公开数据。

---

## 五、进阶按需可选 API 选型指南（不预装，按需求自行扩展）

本 Starter 不预装以下服务，也不会替你上传任何资料；当你的学习或开发遇到对应瓶颈时，可以按下面说明自行申请并接入自己的脚本或项目：

1. **[Google Gemini API（Google AI Studio）](https://aistudio.google.com/apikey)**
   - **作用**：在你自己写的 Python / TypeScript 程序里直接调用 Gemini 模型（文本、长上下文文档理解、图片/音频/视频分析与生成），适合做自动化批处理或搭建 AI 应用。
   - **配置方式**：登录 Google AI Studio 创建 API Key，放到本机环境变量 `GEMINI_API_KEY`（或项目本地 `.env`，务必加进 `.gitignore`）。免费层与计费标准及数据使用条款以 Google AI Studio 官网为准。
2. **[MinerU 文档解析 API](https://mineru.net/apiManage/docs)**
   - **作用**：当本地 MarkItDown 对扫描版学术 PDF、双栏论文排版、复杂 LaTeX 公式和合并单元格表格解析效果不理想时，用 MinerU 做高精度版面还原与公式提取。
   - **注意**：先用公开论文测试效果，按官网指引申请 Token；未发表稿件、保密数据或个人资料上传前须确认有权外发。
3. **[Groq API](https://console.groq.com/)**
   - **作用**：提供极快吞吐的开源大模型推理（如 Llama 系列）以及高性价比 Whisper 语音转写，非常适合写轻量自动化脚本、批量摘要或会议/课程录音转文字。
   - **配置方式**：注册 Groq Console 创建 API Key，写入本机环境变量 `GROQ_API_KEY`。
4. **[Cloudinary](https://cloudinary.com/)**
   - **作用**：面向开发者的免费图片与媒体 CDN 托管，提供自动化压缩、裁剪和稳定外链，适合给个人网站、Markdown 文档或聊天机器人生成公开图片地址。
   - **注意**：仅上传可公开访问的图片资源，不要上传含隐私或凭据的截图。

---

## 六、API 安全红线（务必遵守）

1. **绝不把真实 Key 发进聊天框**：不要粘贴给 AI，不要截图发群，不要传到 GitHub/网盘，也不要把 Key 拼在命令行参数里（容易进终端历史）。
2. **保护好本机权限与备份**：macOS/Linux 保持 `chmod 600 ~/.config/web-research-mcp/keys.json`；Windows 保持安装器设定的当前账户专属 ACL。`configure_api.py` 和安装器产生的 `*.bak` 备份同样属于私有文件，切勿打包转发。
   如果异常退出后向导持续提示文件正被占用，确认所有安装器和向导都已关闭，再删除同目录的空 `keys.json.lock` 并重试。不要删除 `keys.json`。
3. **疑似泄露先撤销**：一旦怀疑某个 Key 泄露，第一时间去对应服务商控制台点击 Revoke / Delete 吊销旧 Key，再重新生成并录入新 Key。
