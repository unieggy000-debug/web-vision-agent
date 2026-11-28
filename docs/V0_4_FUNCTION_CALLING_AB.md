# V0.4 native Function Calling comparison

`AGENT_TOOL_MODE=function_calling` is the operational default. Set
`AGENT_TOOL_MODE=json` in the process environment or the selected project env
file to run the unchanged JSON decision baseline. The project
`.env` and `.env.batch-test` are not changed by this experiment. The mode is
recorded in Trace and Run Artifact.

The function-calling branch uses the configured model and base URL, requests
one function per turn, validates the name and arguments in Python, executes
the existing dispatcher, and sends an assistant `tool_calls` message followed
by a `tool` message with the matching `tool_call_id`. It never executes
natural-language JSON as a business tool. Unknown, multiple, malformed, and
unsafe calls are rejected; repeated invalid decisions stop the run. Existing
repeat detection and Finish Validation are shared with JSON mode.

DeepSeek documents native Tool Calls with `deepseek-flash` and non-thinking
mode at `https://api-docs.deepseek.com/guides/tool_calls/`. This implementation
does **not** enable `strict`: DeepSeek documents it as Beta-only at
`https://api.deepseek.com/beta`, with a restricted schema subset. No paid
compatibility probe has been run. The Python validator remains authoritative
because the API can return invalid or hallucinated arguments even with tools.

## Controlled A/B plan (not executed)

1. Confirm the isolated Supabase test project, snapshot case counts, and pick
   two or three equivalent single-URL tasks with no saved-URL collision. Hold
   model, API endpoint, tool implementations, worker count (`1`), URL inputs,
   timeout, and rubric fixed. Use separate `eval_run_id` values and isolated
   evaluation storage; never point at production.
2. Run JSON and Function Calling once per task, randomized order, with an
   explicit per-run token/cost ceiling and a stop rule for loops. The user must
   approve this paid phase first. Do not interpret `finished` as business pass.
3. Judge each decision separately: syntax-valid response; schema-valid tool
   name and arguments; contextually correct tool choice (human/rubric label);
   valid parameters (including URL/path provenance); repeated call; task
   technical completion; business quality (evidence, persistence, embedding,
   screenshot coverage, truthful completion statement).
4. Compute rates using explicit denominators: syntax and schema per model
   decision, tool choice and parameter validity per proposed call, repeats per
   executed call, completion and business pass per task. Report mean and
   per-task elapsed seconds, decision/vision token usage separately, and API
   cost only when provider usage/pricing is verified. Mark unavailable cost
   `unknown`; do not treat it as zero. Keep Trace/Artifact paths and database
   readback evidence for each run.

Known comparability limits: JSON mode rebuilds compact history each turn;
Function Calling carries native assistant/tool turns. The response formats
necessarily differ in tokens and context. Current offline tests establish
protocol correctness, not DeepSeek account-level compatibility, model quality,
cost or business success in a live run. Redirect/private-network safety and
the native message protocol are covered by offline tests; provider behavior
still requires an isolated live run.
