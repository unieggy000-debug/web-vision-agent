# V0.5 evidence-grounded visual asset pipeline

The operational path remains one site-scoped Agent loop. This change does not
add another Agent or alter the outer batch/orchestration architecture.

1. Browser tools validate the requested public URL, install a navigation guard,
   and validate the final URL after redirects. Private/reserved addresses,
   credentialed URLs, non-standard ports and credential-like query keys fail
   closed.
2. Screenshot capture waits for page paint, rescans a dynamically growing
   `scrollHeight`, captures overlapping viewport segments and records coverage.
   Duplicate bottom captures are suppressed. A segment may be valid because of
   visible paint, readable DOM text, or visible media; the reason is recorded.
3. Vision consumes the usable full page only when reliable. Otherwise it sends
   representative top/middle/bottom segments in one bounded multimodal request.
   Segment IDs, coordinates, observations, analyzed intervals and gaps remain
   attached to the result. Representative sampling is never marked full-page.
4. Before `save_case`, `ground_case_in_history()` matches the case URL against
   successful tools in the same run. Model-authored visual/frontend claims are
   replaced by real tool results. Screenshot paths, coverage and interaction
   evidence are collected from those results, and provenance records the run,
   tools and source steps. With no matching analysis evidence, persistence is
   rejected before Supabase is called.
5. The memory layer applies redaction, writes the normalized case, generates
   the embedding and returns `embedding_ok`. Finish Validation separately checks
   persistence and honest visual coverage declarations.

## Verification

Run all offline and local-browser tests:

```powershell
.venv\Scripts\python.exe -m unittest discover -s scripts -p "test_*.py"
```

For a real evaluation, use only `.env.batch-test`, verify that its Supabase host
differs from `.env`, use `workers=1`, and select a fresh URL. Validate the Run
Artifact, Trace, database row, embedding and screenshot coverage independently;
do not treat `finished` as the business-success verdict.
