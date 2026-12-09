# Figures, Formulas, and Evidence

## Figure, Table, and Formula Reading

When referring to a specific figure or table during guided reading, do not only describe it. First try to show or reconstruct it:

- Treat images from converted Markdown or extraction folders as candidates only. Before embedding them, verify that the image actually matches the cited Figure/Table by checking the rendered content, dimensions, caption, or surrounding PDF page. Do not trust extraction filenames blindly; automatic converters may output icons, placeholders, or unrelated assets.
- For verified extracted image files, embed the absolute local image path in Markdown.
- If an extracted image is wrong, suspicious, tiny, generic, missing its caption, or visually inconsistent with the paper, render the relevant PDF page and crop the actual Figure/Table. Inspect the crop visually before showing it to the user.
- For PDF-only figures/tables, render the relevant page or crop the figure/table area if feasible.
- For text tables, convert the table to a readable Markdown table when extraction quality is good.
- If visual extraction is poor, provide the page number and caption, then explain the limitation.

If the selected reading unit is built around a figure/table or the visual defines the method variants, experiment result, or claim boundary, visual handling is mandatory: either show a verified image/crop/rendered page, reconstruct a text table from reliable extraction, or explicitly state the concrete blocker that prevented rendering. Do not jump from "extracted image mismatch" directly to prose-only explanation when PDF rendering or existing page images are available.

When referring to a formula, always render it in LaTeX before interpreting it. Do not leave formulas only as OCR text or plain inline fragments when they are central to the method. In the **导读**, analyze the formula in detail:

- Define every variable and parameter.
- Explain what the formula computes or optimizes.
- Give the intuition in plain language.
- Explain where the formula sits in the pipeline or algorithm.
- State what would change if one term increases or decreases.
- Identify common beginner misunderstandings.
- Connect the formula to the paper's claim, experiment, or implementation.

For each important figure or table, answer:

- What is the visual's role in the paper?
- What are the axes, rows, columns, metrics, or components?
- What trend or comparison matters most?
- Which claim does it support?
- What does it fail to prove?
- Is the comparison fair and complete?

For formulas and algorithms, rebuild:

- Variables and symbols.
- Inputs and outputs.
- Objective or measurement target.
- Why the formula is needed.
- How it connects to implementation or experiments.

## Experiment Evidence Chain

Do not treat experiments as a list. Map each experiment to a claim:

- Main result: establishes the headline claim.
- Ablation: tests whether each component matters.
- Robustness/generalization: tests whether the effect survives changed settings.
- Baseline comparison: tests whether the method beats meaningful alternatives.
- Case study: illustrates behavior, but rarely proves generality.
- Defense or failure analysis: clarifies boundary conditions.

Always ask whether the experiment proves the claim, merely supports it, or leaves a gap.
