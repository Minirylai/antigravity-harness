---
name: verify-claims
description: "Audits paper claims against results, tables, figures, methods, proofs and cited evidence. Applies to “check this claim” and recalculations, not bibliography-only checks."
---

# Verify Claims

Identify the claims that carry the argument, then inspect their actual evidence. Prioritize contributions, quantitative comparisons, superiority or novelty claims, causal explanations, significance, complexity, and generalization.

Compare definitions and denominators as well as numbers. Recompute relevant differences, percentages, ranks, ties, and aggregated results where needed. Inspect figure axes and table notes; use rendered PDF pages when text extraction can corrupt symbols or values.

Distinguish a proved property from an observation, and a plausible mechanism from one established by the design. Check whether comparison budgets, data, assumptions, and uncertainty justify the wording. A novelty claim requires a scoped literature search; a significance claim requires an appropriate analysis.

Use [claim_audit.py](scripts/claim_audit.py), called with `python3` and its absolute path, only when automated candidate extraction helps. It locates text; it does not establish truth.

For each material issue give the claim, evidence location, reasoning, and a supported rewrite or missing analysis. Revise directly if requested. Preserve valid strong claims; do not hedge every result or append routine capability caveats. Match audit coverage to the user's scope.
