# Web Research MCP

Antigravity 的 `web-research` 使用这套 stdio 服务。可选 Gemini Bridge 也可以转接其中的公开搜索工具。

- `openalex_search` / `openalex_work`：查论文、DOI、BibTeX；无 Key 时做匿名基础查询。
- `exa_search` / `tavily_search`：对应的 Key 至少填一个，多 Key 按用量和配额提示轮换。
- `exa_contents` / `tavily_extract`：公开 URL 提取，有 Key 时走对应服务。Jina Reader 回退默认关闭，按 API 指南选择开启。
- `read_cached` / `research_status`：续读本机提取缓存和检查服务状态。

按 [API 指南](../../docs/API_GUIDE.md) 配置 `~/.config/web-research-mcp/keys.json` 和运行 `server.py --check-usage`。不要给外部服务提交私有 URL、带凭证的链接或本机敏感材料。
