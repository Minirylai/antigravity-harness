---
name: experiment-design
description: "Designs research experiments to test hypotheses, including baselines, ablations, metrics and compute budgets. Not for running experiments or auditing paper claims."
license: MIT
metadata:
  author: Research Reading Agent
  version: 1.0.0
---

# Experiment Design

Translate the intended contribution into falsifiable questions. For each question, identify what observation would support it and what would contradict it. Design the smallest informative set of experiments before adding coverage.

Choose comparisons that isolate the proposed advantage: strong relevant baselines, a simple baseline when informative, and component removal or replacement where it tests the mechanism. Use factorial comparisons when interactions matter; changing one variable at a time is not a universal requirement.

Define metrics, instances or data splits, budgets, tuning protocol, stopping conditions, and failure handling. Match resource and tuning opportunities across methods. For randomized algorithms, choose repeated runs and paired comparisons appropriate to the sources of variation. Separate statistical significance, practical effect size, and performance variability.

Distinguish component ablation from parameter sensitivity, generalization tests, and qualitative analysis. Do not prescribe every category for every paper. Check benchmark leakage, instance selection, failed runs, timeout treatment, and whether aggregation can hide important behavior.

Estimate cost from pilot measurements and the actual experiment matrix. Prioritize experiments by which uncertainty they resolve. State the entrypoint, inputs, outputs, and completion criteria. Planning alone does not authorize a long formal run.

Deliver an actionable plan, preferably a compact table of question, comparison, metric, budget, and interpretation. Reuse existing project records; add a separate planning document only when useful or requested.
