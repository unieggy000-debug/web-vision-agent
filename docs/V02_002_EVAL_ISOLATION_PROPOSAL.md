# V02-002 evaluation data isolation proposal (not applied)

Scope: **only** Supabase project `dqttwucfrdslviuljnkj` (`vision-agent-eval-test`). This document proposes changes; it does not execute SQL, alter `research_cases`, or run the Agent.

## Existing state, read-only checked

- `public.research_cases`: one preserved case; `url` is unique, `embedding` is `vector(384)`; RLS enabled, no policies, only `service_role` table grants among API roles checked.
- `public.match_research_cases(vector, double precision, integer)`: `SECURITY INVOKER` (not definer); execute ACL lists `postgres` and `service_role` only. It reads `research_cases` and has no evaluation scope.
- Because `research_cases.url` is unique, another V02-002 run cannot create a new case for the same normalized URL in that table. Reusing the old case is not a persistence pass.

## Proposed test-only schema (requires approval)

Create `public.eval_research_cases` with the existing case fields (`id`, `title`, `url`, `screenshots`, `visual`, `interaction`, `frontend`, `replication`, `embedding vector(384)`, `created_at`) plus non-null `eval_run_id` and `normalized_url`. The `id` is a unique per-case identifier. Add `unique (eval_run_id, normalized_url)`; **do not** add global uniqueness on `normalized_url`. Require non-empty `eval_run_id` and `normalized_url`. Do not copy, update or delete any existing row in `research_cases`.

Create a separate `public.match_eval_research_cases(query_embedding vector, match_threshold double precision, match_count integer, p_eval_run_id text)` function that filters `eval_run_id = p_eval_run_id` **inside the SQL before ordering/limiting**. Use `SECURITY INVOKER`, a fixed search path and the same output fields as the production RPC. The run ID parameter is required and non-empty; no default and no fallback to `match_research_cases`.

Enable RLS on the new table immediately. Grant only the needed `SELECT`/`INSERT`/`UPDATE` privileges on it to `service_role`; grant no table privileges to `anon` or `authenticated`. Revoke `EXECUTE` on the new RPC from `PUBLIC`, `anon` and `authenticated`; grant it only to `service_role`. No `SECURITY DEFINER` function or public view. Keep the service key exclusively in the local ignored test env file; never send it to a browser.

## Proposed application routing (requires approval before implementation)

Evaluation mode must be explicit, e.g. `VISION_AGENT_MODE=eval` and a validated non-empty `VISION_AGENT_EVAL_RUN_ID`, together with `.env.batch-test` whose Supabase project host is different from `.env`. Fail closed on missing/malformed settings. Production mode retains `research_cases` and `match_research_cases` exactly as today. Do not infer eval mode merely from the test project URL.

Every path below must share one immutable run-scoped context, not rely on the LLM to supply an ID:

| Path | Required eval-mode scope |
| --- | --- |
| `save_case`, `_find_by_url` | `eval_research_cases`, equality on `(eval_run_id, normalized_url)`; insert both fields |
| `update_case_embedding` | Select/update by both `eval_run_id` and case `id`; never update a production row |
| `search_memory` semantic | Call only `match_eval_research_cases` with `p_eval_run_id`; no production RPC fallback |
| `search_memory` keyword fallback / `_fetch_all_cases` | Select only rows with matching `eval_run_id` |
| `get_research_cases` (including requested IDs) | Select only rows with matching `eval_run_id` |
| Batch duplicate-URL preflight | Read only `eval_research_cases` by `(eval_run_id, normalized_url)`; reject duplicates within one run, allow the same URL in another run |
| Post-run verification | Confirm inserted ID, `eval_run_id`, normalized URL and non-null 384-dimensional embedding in the new table |

Batch worker must receive the mode and run ID before Agent startup. The run ID should be a new evaluation attempt identifier, separate from the Agent's `run_id` and `batch_id`; propagate it to Trace/Run Artifact for audit. Existing Library/report/verification helpers that read cases must use the same scope or be disabled in eval mode. The Agent Loop, prompts and tool-call protocol need not change.

## Approval-gated verification

1. In the **test project only**, apply schema and RPC; inspect RLS, table grants, function `prosecdef` and execute grants. Verify anonymous and ordinary authenticated access cannot select/insert/call the RPC; verify service-role access can, without displaying keys.
2. Offline tests with a fake Supabase client: assert every read/write path carries the same run ID, production routing is unchanged, and an absent run ID fails closed.
3. Test project integration: create one case for URL U in run A and another for U in run B; same-run duplicate is rejected; semantic and keyword reads in A cannot see B or legacy `research_cases`; embedding update is run-scoped. Do not touch the old Vercel row.
4. Only after that, and with separate authorization for paid E2E, re-run V02-002 once and check the new case in the eval table.

Current status: **proposal only**. The new table/RPC do not exist; their permissions and runtime behavior cannot yet be verified.
