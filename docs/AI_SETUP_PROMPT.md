# 可直接粘贴给 Antigravity

把下面这段交给已经打开 Starter 目录的客户端：

```text
请在当前会话帮我安装这个 Starter。先读 README.md 和 docs/API_GUIDE.md，确认当前目录和系统，只操作 Starter 与我的配置目录，不改变登录、已有 MCP、插件或项目配置。
先运行 python（或 python3）-B scripts/audit_public_release.py，再用本系统安装脚本的 dry-run 预览。列出缺少的 Python、Node/npm、uv 或 Chrome；不要替我重装已用软件。若审计或预览失败，停在失败点说明如何修复。
前置齐全时执行安装，再运行 verify_starter.py。默认不安装可选插件、不启动 Gemini Bridge、不重启正在使用的客户端。完成后告诉我如何重开 Antigravity、检查 MCP 列表，并用 OpenAlex 或 Context7 验证一个公开样例。
如果我选择配置研究 API，给出官网入口和系统终端向导 configure_api.py 的命令；让我自己在系统终端输入。不要读取、请求、回显、复制或上传我的 Key。我说填好了，再运行仅报状态的体检。需要消耗额度的实测，先问我。
```
