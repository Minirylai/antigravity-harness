# Sources and Reading Triage

## Input Handling

Support these inputs:

- arXiv, DOI, OpenReview, ACM/IEEE, USENIX, PMLR, conference, or project links.
- Local PDF files.
- Converted Markdown, HTML, or text.
- Paper title plus venue or rough topic.
- PDF plus existing notes, slides, or partial summaries.

For links or titles, retrieve the most authoritative available version before reading. For local PDFs, inspect page count, text extractability, title, abstract, sections, figures, tables, equations, and appendix. If PDF extraction is poor, report the issue and choose a fallback: render key pages visually, use HTML/ar5iv if available, or continue with a lighter path.

When the paper is recent, the source may have changed, or exact bibliographic details matter, verify live sources before making claims.

## Source and Background Discipline

Do not answer professional background questions, related-paper questions, method-origin questions, dataset/benchmark facts, or latest-field-status questions from memory or guesswork. When such a question appears during reading, pause the local interpretation, search the web or academic sources, retrieve the most authoritative primary source available, read the relevant original text, and summarize it with clear source attribution before returning to the paper.

Prefer original papers and official scholarly pages: arXiv, OpenReview, ACM, IEEE, USENIX, PMLR, ACL Anthology, NeurIPS/ICML/ICLR/CVPR/AAAI proceedings, project pages, official datasets/benchmarks, or publisher pages. Use secondary sources only to discover primary sources, not as the final basis for claims unless no primary source is accessible. For fast-moving fields, check current academic sources and say what date/source was verified. Separate source-backed facts from inference or speculation.

## Academic Search Protocol

When background search is needed, prioritize top-tier conference and top-tier journal sources before blogs, tutorials, or general web pages. Choose venues by field: NeurIPS/ICML/ICLR, ACL/EMNLP/NAACL, CVPR/ICCV/ECCV, SIGKDD/WWW/SIGIR, ACM CCS/IEEE S&P/USENIX Security/NDSS, SOSP/OSDI/SIGCOMM, CHI/UIST, Nature/Science/Cell and strong field journals where relevant. Treat "top-tier" as field-dependent: prefer the venue hierarchy normally used by researchers in that subfield, and say when a source is only an arXiv preprint or workshop paper. If the paper itself cites a background work, retrieve that cited paper first and follow the citation/source trail before doing a broad search; otherwise search authoritative scholarly indexes and proceedings.

Use Google Scholar, Semantic Scholar, DBLP, OpenReview, ACL Anthology, arXiv, publisher/proceedings pages, official project pages, and official dataset/benchmark pages as appropriate for the field and question.

Use this order:

1. Locate the original paper or official artifact page.
2. Confirm title, authors, venue/date, version, and whether a newer version exists.
3. Read the abstract plus the specific section needed for the current question. For method-origin or formula questions, inspect the method/formula text, not only the abstract.
4. Summarize only what the source supports. Mark anything beyond the source as inference or exploratory thinking.
5. Return to the current paper and explain how the background source changes the reading of the current unit.

If multiple sources conflict, prefer the peer-reviewed or official version, note the conflict briefly, and avoid pretending the issue is settled.

## Value Triage Defaults

When judging whether a paper deserves light reading, standard guided reading, or heavy deep reading, use this default priority order:

1. **Venue and partition first**: For computer science papers, check the CCF category (A/B/C where applicable). For journal papers, check the relevant journal partition/ranking used in the user's context, such as Chinese Academy of Sciences partition, JCR quartile, or the field's accepted ranking system. Higher-ranked venues normally deserve slower reading and more careful note-taking.
2. **Paper type adjustment**: Method, theory, benchmark, dataset, and system papers are usually more worth deep reading than ordinary surveys because they contribute reusable mechanisms, formulas, artifacts, or experimental designs. Surveys are usually read more selectively unless they are landmark surveys, field-defining taxonomies, or directly needed for literature mapping.
3. **Citation exception**: A highly cited paper can override a weaker venue/ranking. If a lower-ranked or non-top-venue paper has unusually high citations for its age and field, treat it as potentially important and explain why it may deserve standard or heavy reading despite the venue.
4. **Age and field normalization**: Do not compare raw citation counts across old/new papers or across fields without caution. Prefer citation-per-year, field norms, and whether later strong papers build on it.
5. **User relevance override**: A lower-ranked paper can still deserve heavy reading when it is directly relevant to the user's thesis, reproduction target, method design, or PPT/topic preparation.
6. **Verification discipline**: Venue ranks, journal partitions, CCF categories, and citation counts can change or be source-dependent. When value triage matters, verify the current ranking/citation information from authoritative or widely used sources and state the source/date. If verification is unavailable, mark the ranking or citation claim as unverified instead of guessing.
