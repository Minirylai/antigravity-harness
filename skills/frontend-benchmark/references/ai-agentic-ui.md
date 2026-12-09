# AI 对话与 Agentic UI 选型

先判断难点在**聊天组件**还是**前后端事件契约**。已有 React 项目优先复用成熟 UI；已有服务端页面、只需局部增强时，优先沿用原栈，按需对齐 AG-UI。

## 协议层：AG-UI 连前端，MCP 连工具与数据

| 层 | 负责什么 | 官方依据 | 选型边界 |
|---|---|---|---|
| AG-UI 1.0（Agent-User Interaction Protocol） | Agent 和用户界面之间的有序事件流：消息、工具调用、共享状态和人工中断 | [正式规范](https://docs.ag-ui.com/spec/1.0)、[JSON Schema](https://docs.ag-ui.com/spec/1.0/schema.json)、[官方仓库（MIT）](https://github.com/ag-ui-protocol/ag-ui) | 不负责模型调用、任务调度、持久化或鉴权；1.0 指协议版本，不等于框架或 SDK 包版本 |
| MCP（Model Context Protocol） | AI 应用或 Agent 发现和调用工具、读取资源与数据 | [官方架构](https://modelcontextprotocol.io/docs/learn/architecture) | MCP 工具结果经 Agent 筛选后再送到前端；不要用 MCP 消息替代 UI 事件流，也不要把凭据下发浏览器 |

### 先确定页面要消费的事件

| 能力 | AG-UI 1.0 事件或字段 | UI 约定 |
|---|---|---|
| 消息与运行 | `RUN_STARTED`、`RUN_FINISHED`、`RUN_ERROR`；`TEXT_MESSAGE_START`、`TEXT_MESSAGE_CONTENT`、`TEXT_MESSAGE_END` | 用 `runId` / `messageId` 定位，按到达顺序追加；断流无终态时显示连接中断，不判为成功 |
| 工具调用 | `TOOL_CALL_START`、`TOOL_CALL_ARGS`、`TOOL_CALL_END`、`TOOL_CALL_RESULT` | 按 `toolCallId` 关联卡片；参数流闭合不代表工具已跑完，等结果再更新，工具输出按不可信内容处理 |
| 状态同步 | `STATE_SNAPSHOT`、`STATE_DELTA`（JSON Patch） | 先有基线，再顺序应用差量；丢失基线时走应用的快照恢复，不猜测状态 |
| 人工审批（HITL） | `RUN_FINISHED.outcome.type = "interrupt"`，以 `RunAgentInput.resume` 回答 | 中断会结束本次 run。审批后沿用 `threadId`，用新 `runId` 开下一次 run，补齐所有待处理的 `interruptId` |

按[中断与恢复规范](https://docs.ag-ui.com/spec/1.0/basic/patterns/interrupt-resume)区分「明确拒绝」和「没有回答」：按业务 `responseSchema` 提交允许或拒绝，放弃中断才用 `cancelled`，不能通过省略来跳过审批。

### 路线 A：React / Next.js 直接对接

- 聊天是主界面：用 assistant-ui 的 AG-UI runtime 接现有端点（`@assistant-ui/react-ag-ui`）。先实测目标版本的事件和附件适配，再接自定义工具卡、引用卡或进度区。
- Agent 嵌入已有应用、要读写页面状态或展示交互式结果：优先看 CopilotKit 的 AG-UI 接入。已有运行时则复用；只有鉴权、同源代理或编排确有需要时才加服务器桥接。
- 已用 Vercel AI SDK UI：继续用现有[消息流协议](https://ai-sdk.dev/docs/ai-sdk-ui/stream-protocol)。若确需与 AG-UI 互通，在接入边界做显式映射或换兼容 runtime；两种 SSE 数据流不是同一种协议。

### 路线 B：FastAPI + 原生 ESM，轻量对齐标准

| 步骤 | 最小实现 | 验证边界 |
|---|---|---|
| 打开运行 | 原生 ESM 用 `fetch` POST 发送符合 schema 的 `RunAgentInput`；FastAPI 按[标准传输](https://docs.ag-ui.com/spec/1.0/basic/transports)返回 `text/event-stream` | 直接消费 POST 响应流，原生 `EventSource` 不能直接提交这份 POST 请求 |
| 消费事件 | 每帧 `data:` 放一个标准事件 JSON，空行结帧；前端按 SSE 帧、再按事件 `type` 更新局部 DOM | 网络 chunk 不等于一帧；测帧跨 chunk、中文 UTF-8 跨块、反向代理缓冲和缺终态断流 |
| 解耦与恢复 | 后端把已有任务状态投影为标准事件；前端事件归约与渲染分离，事件样本对照 1.0 schema | 不需要引入 React、Node 服务或重工作流依赖；断线重放、恢复检查点和副作用幂等是应用契约 |

只实现真实用到的事件家族，按规范处理已声明的能力；不要把自定义 `progress` 冒充标准事件。应用进度可放在约定的共享状态，或以命名的扩展承载；跨客户端使用前固定版本并验证进度与中断字段。

把「断线」和「待审批」分开：前者先查询已有 run 的状态再决定重连或重试，后者等待用户决定再开新 run。浏览器禁用按钮只是反馈，服务端仍要鉴权、防重复提交，并避免在事件中返回敏感工具参数。

## 组件层：让实际连接方式决定复用对象

| 项目 | 适用栈 | 官方仓 / 文档 | 许可证 | 复用 / 自研边界 |
|---|---|---|---|---|
| assistant-ui | React / Next.js，对话是主界面 | [仓库](https://github.com/assistant-ui/assistant-ui) / [runtime 选择](https://www.assistant-ui.com/docs/runtimes/pick-a-runtime) | MIT | 复用 Thread / Composer / Message、流式消息、工具调用卡片、消息分支、文件上传与 Generative UI；可接 AG-UI、Vercel AI SDK、LangGraph 或自定义后端。按 runtime 实测分支、持久化与附件，业务卡片和上传策略自有 |
| Vercel AI SDK UI | TypeScript 已用 AI SDK；React 或官方支持的其他前端适配 | [仓库](https://github.com/vercel/ai) / [UI 文档](https://ai-sdk.dev/docs/ai-sdk-ui/overview) | [Apache-2.0](https://github.com/vercel/ai/blob/main/LICENSE) | 复用输入、消息流、工具和请求状态管理；视图、文献卡片和归档按应用做；不要把 UI hooks 当现成聊天设计系统 |
| CopilotKit | React / Next.js，Agent 深度嵌入界面 | [仓库](https://github.com/CopilotKit/CopilotKit) / [AG-UI 接入](https://docs.copilotkit.ai/agentic-protocols/ag-ui) | [MIT（仓库开源代码）](https://github.com/CopilotKit/CopilotKit/blob/main/LICENSE) | 复用共享状态、前端工具、侧栏、Generative UI 与 HITL 接入；掌握状态写权限和审批规则，单一聊天页通常不用整套 |
| KaTeX | 任意 Web 栈，公式多、可离线 | [仓库](https://github.com/KaTeX/KaTeX) / [本地部署](https://katex.org/docs/browser) | MIT | 复用排版，不写公式渲染器；项目内固定版本并随站点交付 JS、CSS 和字体，不依赖远程 CDN |

开源仓许可证不覆盖同品牌托管服务、商用扩展或第三方素材；依固定版本复核实际启用的包。只允许预注册组件渲染 Generative UI 的结构化数据，不执行模型提供的 HTML 或脚本。

## 科研与长文：决定是否可用的五件事

| 能力 | 推荐实现 | 最小实测 |
|---|---|---|
| 流式 Markdown + 本地 KaTeX | 批量更新流尾；围栏代码和公式闭合后再渲染，已完成块保持稳定；关闭原始 HTML 或安全净化，KaTeX 不开启不可信输入的 `trust` | 跨块拆分中文、表格、代码和行内/行间公式；断外网确认字体随 CSS 加载，不显示空白 |
| 文献引用溯源卡片 | 按稳定来源 ID 关联段落；卡片显示标题、作者/年份、DOI 或原文链接、可定位页码/章节和支撑摘录 | 点引用能回到真实来源及证据；缺元数据标未核验，找不到定位不伪造页码 |
| 长任务进度 | 展示阶段、已完成项和失败原因；有可信总量才用确定进度条，否则显示不定进度 | 并行请求交错更新时归因正确；中断、失败和仍在运行可区分 |
| 审批与恢复 | 明示将执行的动作、影响和所需决定；服务端保存业务检查点和授权事实；重复点击不重复执行 | 实测同意、拒绝、过期及刷新后恢复，确保未授权动作不会发生 |
| 防闪烁与滚动锚定 | 稳定消息键和引用区高度；仅靠近底部时自动跟随，向上阅读时保留锚点并提供回到底部按钮 | 流式追加、切分支和窄屏换行时不抢滚动、不丢键盘焦点 |

## 最终判定

| 判定 | 适用条件 | 采用范围 |
|---|---|---|
| 直接复用 | 已有 React，或已经使用 AI SDK 且聊天状态能接入 | 用对应 runtime 和原语；把文献溯源、审批策略等业务语义留在应用 |
| 轻量对齐协议 | 现有 FastAPI/SSR/静态壳，仅需流式聊天或局部 Agent 控件 | 用原生 ESM + AG-UI SSE；先验证消息和终态，再增加真实需要的工具、进度与恢复 |
| 暂不引入重框架 | 小规模自托管，单机可处理任务，暂未证明跨节点恢复或排障瓶颈 | 沿用现有进程、日志和必要持久化；不为对齐协议增设重型观测栈、工作流集群或额外前端服务 |

立项时拿一条真实会话做端到端试接，覆盖公式、引用、工具结果、交错进度和审批。若选择轻量路线，关键是跨流状态能复现，而不是依赖项数量看起来少。
