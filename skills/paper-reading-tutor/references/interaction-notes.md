# Interaction Notes

## Automatic Note File

When a local workspace or project filesystem is available, maintain one paper-specific note in the project root. The project root means the current workspace root, project root, or current working directory unless the user gives another folder. The filename must follow the paper-title + date + 阅读笔记 pattern: `<paper-title> <YYYY-MM-DD> 阅读笔记.md`, where the title comes from the authoritative source or PDF metadata, the date is the current local date, and the title is shortened only enough to remain filesystem-safe. Remove or replace Windows-invalid filename characters (`\ / : * ? " < > |`) and collapse excessive whitespace.

Create the note file immediately after the paper title has been identified when file writing is available. Until then, keep only transient notes in the response or working memory. After creation, append to the same file after each reading unit and correction loop. If the same paper/date file already exists, inspect its heading/title first; append only when it matches the same paper. If it does not match, ask before writing. Do not overwrite an existing note or create duplicate note files unless the user explicitly requests that. If file writing is not available, maintain the same note fields in conversation state and clearly mark the note as unsaved.

### Interaction Note Schema

Before moving to the next reading unit, append to the same file when file writing is available; otherwise update the unsaved conversation note with this structure:

```markdown
## 交互记录：<section / page / paragraph range>

- 单元功能：background / gap / method / formula / experiment / limitation / writing move
- 原文核心含义：
- 本轮知识点：
- 关键细节：
- 读者回答：
- 读者错误或不精确处：
- 纠偏后的表述：
- 待补背景：概念 / 论文 / 数学 / 数据集 / 方法
- 开放问题：不足 / 替代设计 / reviewer concern / future work
- 外部检索：未使用 / 已使用，列出来源和 verified date
- 可用于组会的一句话：
- 下一步阅读提醒：
```

Use the exact heading `## 交互记录：...` for full unit notes. Do not substitute near-synonyms such as `互动记录`. For follow-up turns within the same reading unit, append a compact `### 追问补充：<topic>` under the same unit note instead of duplicating the full schema; include the reader's improved formulation, the tutor's confirmation or correction, and any group-meeting-ready sentence.

Keep this note concise. It is not a raw chat log; it records what changed in the reader's understanding.

In non-interactive test mode, use the same schema and write `test-placeholder / no live answer` for reader-specific fields such as 读者回答, 读者错误或不精确处, and 纠偏后的表述 when no real answer exists.
