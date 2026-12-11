---
name: code-review
description: "审阅分支、PR 或工作树：先采集只读证据包，再在独立 Gemini 会话按 Standards 和 Spec 顺序审查。"
---

# 用同一份证据顺序查两轴

1-3 行且不改变行为、接口或权限的微调，直接核对需求和相关行。其余改动先采集，再审查。

**在本机固定证据。** 从已安装的可信技能目录运行 [review_packet.py](scripts/review_packet.py)，不运行待审仓库的脚本：

```text
python -I -B scripts/review_packet.py --cwd /path/to/repo --base main --requirement-file /path/to/issue.txt --probe "git diff --check" --json
```

也可用 `--requirement` 传原话。`--base` 取指定提交与 HEAD 的共同祖先，省略则用 HEAD；对比当前工作树净结果。Git 增删行数只计跟踪文件，未跟踪文件单列。包内包含原需求、基准、每项工作树原始字节的 `content_sha256` 与 `bytes`、汇总整包正文的 `candidate_sha256`、变更清单与统计、疑似凭据和 U+00B7 的命中行号、探针退出码及 `untested`。若存在无法安全取指纹的条目，`candidate_sha256` 为 `null`，仅用于定位问题。未许可的探针按序号记为未测；项目测试不自动运行。要保存，用 `--out` 指向仓库外的新文件。

**新开一个隔离的 Gemini 会话**，不续用实现对话。只给原需求、证据包与被引源码（相关 diff、规范、调用和测试，凭据处脱敏）；不给作者辩词、历史对话或旧评语。交接时，审查者须在实际读取源码的工作树上按同一基准复算 `candidate_sha256` 并在回执注明；**只有 `candidate_sha256` 非空且与证据包一致才可签收放行，若为 `null` 或不一致则不得放行，须重新采集并复核变化的正文。** 审查者只读，在这个会话内依次完成：

1. **Standards**：引用仓库规范与 `文件:行`，检查接口兼容、权限边界、错误恢复和测试覆盖。
2. **Spec**：对照原需求找遗漏、错误和越界，写清用户后果；没有原始规格就标为未测，不以作者总结代替。

分别给出两轴判断；非零退出是实测失败，`untested` 是证据缺口。两轴到此结束，不追加第三轮审查。
