---
name: pandoc-docx-template
description: "用 Pandoc 互转 Markdown 和 Word DOCX。用于中文/SCI 模板、标题编号、列表缩进及处理 HTML 标签、图注、颜色和行内代码的 Lua 滤镜。不用于直接编辑 Word。"
---

# Pandoc：Markdown 和 Word 互转

1. 运行 `pandoc --version`。从技能目录解析脚本和滤镜路径；输入和输出可用绝对路径。
2. Markdown 转 Word：`python scripts/md2docx.py in.md -o out.docx`。默认用 Pandoc 内置样式；有论文或机构模板时加 `--reference 自己的模板.docx`。
3. Word 转 Markdown：`python scripts/docx2md.py in.docx -o out.md --media-dir assets`。
4. 只需要直接转换时，给 `md2docx.py` 加 `--direct`；默认先经过 HTML，方便保留常用标签、颜色和图注。转换脚本使用 [汇总 Lua 滤镜](markdown-to-docx.lua)，需要时可从 [Lua 目录](lua/) 选单独滤镜。
5. 检查输出在目标 Word 应用中的样式、标题编号、图表、分页和公式。修改 Word 文档本身时用 `academic-office`。
