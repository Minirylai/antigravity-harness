# 通用 Web、Dashboard、可视化与落地页选型

先沿用现有框架、路由、设计 token，再替换最难维护的一层。下面的许可证是所链接开源项目的口径；实际采用时核对固定版本、具体包和随附素材。

## 组件与无障碍原语

| 项目 | 适用栈 | 官方仓 / 文档 | 许可证 | 复用 / 自研边界 |
|---|---|---|---|---|
| shadcn/ui | React + Tailwind，允许组件源码进入项目 | [仓库](https://github.com/shadcn-ui/ui) / [文档](https://ui.shadcn.com/docs) | MIT | 复用可改写的组件源码和样式起点；沿用或映射现有 token，按已有原语选对应 registry；复制后的升级、变体和访问性由项目维护 |
| Radix UI Primitives | React，需要可组合的 headless 控件 | [仓库](https://github.com/radix-ui/primitives) / [文档](https://www.radix-ui.com/primitives/docs/overview/introduction) | MIT | 复用 Dialog、Menu、Select 等的行为；自定义表层样式和组合，别为改圆角重写焦点管理 |
| Base UI | React，需要无样式控件并自管 CSS，尤其是组合输入 | [仓库](https://github.com/mui/base-ui) / [文档](https://base-ui.com/react/overview/about) | MIT | 复用 Combobox、表单控件或弹层；用项目 CSS 表达品牌；与旧 MUI Base 区分，不因组件重叠全量迁移 |

现有 React 设计系统优先补原语，没有系统且 Tailwind 已在栈中再选 shadcn/ui。对同类弹层只保留一套主原语，验证 Escape、焦点归还、屏幕阅读器命名和窄屏溢出。

## 数据表、服务端状态与路由

| 项目 | 适用栈 | 官方仓 / 文档 | 许可证 | 复用 / 自研边界 |
|---|---|---|---|---|
| TanStack Table | React 或有适配器的 Web 栈；多排序、筛选、列状态 | [仓库](https://github.com/TanStack/table) / [文档](https://tanstack.com/table/latest) | MIT | 复用 headless 表格状态；表格语义、渲染、服务端分页和权限仍由项目负责；小型只读表先用 HTML |
| TanStack Query | React、Vue、Svelte 等适配栈，需要共享服务端状态 | [仓库](https://github.com/TanStack/query) / [文档](https://tanstack.com/query/latest) | MIT | 复用缓存、请求失效、刷新和 mutation 管理；业务约束自有，临时焦点、表单草稿留本地 |
| TanStack Router | 支持的类型化 SPA 栈，特别是需要可分享 URL 筛选的 React 应用 | [仓库](https://github.com/TanStack/router) / [文档](https://tanstack.com/router/latest) | MIT | 复用类型化路由、参数和 loader；Next.js 或现有成熟路由继续沿用，勿为单页局部查询叠第二套路由 |

为筛选条件选一处真源：需要回退和分享的读 URL，服务端查询由查询层管理，表格只呈现当前结果。数据大时优先验证检索和分页约定，不用虚拟滚动掩盖一次加载全部数据。

## 图表与可视化

| 项目 | 适用栈 | 官方仓 / 文档 | 许可证 | 复用 / 自研边界 |
|---|---|---|---|---|
| Recharts | React，常见 SVG 折线、柱图与小倍图 | [仓库](https://github.com/recharts/recharts) / [文档](https://recharts.github.io/) | MIT | 复用 React 图元与 tooltip；只自定义编码和标注；点数大先实测 SVG，而非默认继续叠节点 |
| Apache ECharts | 跨框架 JavaScript / ESM，复杂联动、缩放或较大数据集 | [仓库](https://github.com/apache/echarts) / [文档](https://echarts.apache.org/en/index.html) | Apache-2.0 | 按需加载图表及渲染器，复用交互；地图数据另核许可，语义摘要和替代表格仍由应用提供 |
| Tremor | React + Tailwind，仪表盘指标、图表及成组控件 | [Raw 仓库](https://github.com/tremorlabs/tremor) / [文档](https://www.tremor.so/docs/getting-started/about) / [NPM 仓库](https://github.com/tremorlabs/tremor-npm) | Apache-2.0（Raw 与 NPM） | 新界面可择取 Raw 源码；已有 NPM 接入按需沿用。只要一张图时别引入整套样式，不把商业模板视作同许可 |
| Observable Plot | JavaScript / ESM，探索性和科研统计图 | [仓库](https://github.com/observablehq/plot) / [文档](https://observablehq.com/plot/) | ISC | 复用 marks、facets 和统计变换；需要复杂应用级交互时在项目内编排，不把图形语法当分析验证 |

按真实数据量比较初渲染、缩放/筛选响应和长任务。图表应保留单位、时间域、空缺语义、键盘可得信息和可复制的数据摘要，不靠颜色单独分辨状态。

## 动效与平台原生能力

| 项目 | 适用栈 | 官方仓 / 文档 | 许可证 | 复用 / 自研边界 |
|---|---|---|---|---|
| Motion | React、JavaScript 或 Vue，手势和复杂布局动画 | [仓库](https://github.com/motiondivision/motion) / [文档](https://motion.dev/docs) | MIT（开源库） | 复用布局过渡或手势；颜色、透明度微反馈先用 CSS，Motion+ 另查条款 |
| CSS / View Transitions API | 目标浏览器支持的原生 Web，同页或跨文档视觉过渡 | [MDN](https://developer.mozilla.org/en-US/docs/Web/API/View_Transition_API) | Web 平台 API，无新增依赖 | 作为非阻断增强；不支持时仍能导航和更新内容，不阻塞高频数据变化 |
| Popover API | 原生 Web，非模态提示或轻菜单容器 | [MDN](https://developer.mozilla.org/en-US/docs/Web/API/Popover_API) | Web 平台 API，无新增依赖 | 用原生显示和关闭行为；不自带菜单键盘语义，也不要用它替代模态 `dialog` |
| CSS Anchor Positioning | 原生 Web，触发点附近的提示、菜单和层定位 | [MDN](https://developer.mozilla.org/en-US/docs/Web/CSS/CSS_anchor_positioning) | Web 平台 API，无新增依赖 | 能力检测后启用，保留常规定位；复杂碰撞、嵌套滚动先实测，不凭桌面截图认定可用 |

按 `modern-web-guidance` 核验目标浏览器，保留键盘路径和 `prefers-reduced-motion`。动效用于说明关联或状态变化，不负责提供唯一反馈。

## 轻量无构建：局部增强，不重做 SPA

| 层 | 建议 | 引入更重方案的门槛 |
|---|---|---|
| 页面骨架 | SSR / 静态 HTML 保留真实表单、链接和内容；逐个增强独立区域 | 变化需要跨多个交互区共享客户端状态，且单页挂载、销毁确已失控 |
| 模块 | `<script type="module">` 加载项目自己的 ESM 插件；一个插件管一个区域，显式撤销监听；外部依赖按版本本地交付 | 模块图、资源编译或兼容要求确有需要才构建，不因一个浮层、图表或筛选把应用推翻 |
| 样式 | 本地 CSS 自定义属性承载 surface、ink、accent、semantic、间距和字号；保留可见焦点 | 多团队共享交互变体和发布节奏时再引入完整组件系统 |
| 部署 | 低内存、CPU-only 单机优先沿用既有服务和静态资源；按路由加载较重的图表模块 | 用实际首屏传输、交互卡顿、服务端内存判断；无构建不等于不需要预算或测试 |

## 判定与合规

| 页面目标 | 默认路线 | 何时改选 |
|---|---|---|
| 表单和内容为主的后台 / 开发者控制台 | 现有原语 + HTML 表格；确需复杂行列状态时用 TanStack Table | 需要被分享的复杂筛选才上类型化 URL；有跨页缓存需求才加 Query |
| 指标看板或科研探索 | React 常用图从 Recharts 或 Tremor 起；非 React/复杂联动用 ECharts；统计分面优先 Plot | 以真实数据、交互范围和空值/单位表现决定，不重叠引入多套图表引擎 |
| 落地页 / 编辑式展示 | 现有 SSR 或静态页 + CSS token + 平台增强 | 多元素联动确需时局部用 Motion；编辑发布流程单独选型，不为视觉效果改变路由架构 |

### 先测会改变选型的约束

| 约束 | 对照动作 |
|---|---|
| 数据规模不明确 | 用一批常见数据和一批接近实际峰值的数据做首渲染与筛选；数据下载和 DOM 渲染分别计时 |
| 现有设计系统不可替换 | 只试一个复杂控件，确认 token、验证错误和焦点归还能接入，再决定是否扩用 |
| 部署不宜新增常驻进程 | 在目标机器上对照有无增强时的内存和关键路径；将浏览器资源开销与服务端资源开销分开 |

优先选择 **MIT / Apache-2.0 / ISC 等宽松许可**，保留许可与版权声明，Apache-2.0 按要求处理 NOTICE 和修改标记。分发或网络部署涉及 AGPL 时，先评估组合方式及其网络源码义务；若产品不能满足要求，选用宽松许可替代，不把所有相邻服务一概视为受同一许可约束。

验收用真实页面验证窄屏、键盘、加载/空/错态、减少动效和慢网。删掉不能通过这些场景解释其价值的新增依赖。
