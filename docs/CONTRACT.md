# orchcompare — Lane Contract (read before building any lane)

The FOUNDATION (L0) is frozen. Build your lane against these interfaces; do not
modify L0 files. Each lane owns a **disjoint subdirectory** so parallel work
never conflicts.

## Frozen interfaces (in `core/` and `adapters/base.py`)

- `core.schema.RunRecord` / `Metrics` / `JudgeScores` / `VerifierCheck` — the
  per-cell record. `Metrics` fields are `None` when a tool lacks the concept
  (never 0). Serialize via `RunRecord.to_dict()` / `.from_dict()`.
- `core.sandbox.provision(...) -> Sandbox`, `input_hash(...)`, `utcnow_iso()`.
- `core.pricing.cost_usd(model, tokens_in, tokens_out, tokens_cache)`.
- `adapters.base.OrchestratorAdapter` (ABC) with `TaskSpec`, `RawRun`.
- `docs/leaderboard.schema.json` — the FROZEN shape of `leaderboard.json`.

## Lane ownership

| Lane | Subdir / files | Builds against |
|------|----------------|----------------|
| L-A Claude adapter | `adapters/claude_superpowers.py` + `tests/fixtures/claude/*` | `adapters/base.py`, `core/pricing.py` |
| L-B localllm adapter | `adapters/localllm_abuddi.py` + fixtures | base + pricing; service `:8000` |
| L-C OpenHands adapter | `adapters/openhands.py` + fixtures | base + pricing |
| L-D Scoring | `scoring/verifier.py`, `scoring/judge.py` + fixtures | `core/schema.py` |
| L-E Task suite | `tasks/<id>/{task.yaml,workspace/,verify.py,rubric.md}` | task format below |
| L-F Aggregation | `report/aggregate.py` | `core/schema.py`, leaderboard schema |
| L-G UI | `ui/index.html`, `ui/app.js`, `ui/style.css`, `serve.py` | leaderboard schema |
| L-H Runner | `runner.py` | everything (integration) |

## Adapter contract (L-A/B/C)

```python
class MyAdapter(OrchestratorAdapter):
    name = "mytool"
    @property
    def version(self) -> str: ...
    def run(self, task, workspace_dir, logs_dir, timeout_s) -> RawRun: ...
    def collect_metrics(self, raw: RawRun) -> Metrics: ...
```

- `run()` must NOT raise on ordinary tool failure — set `RawRun.failure_class`
  (`ok|timeout|wrong_output|crashed|refused|error`) and `error_text`.
- `collect_metrics()` is PURE (no network/tool calls) so it is unit-testable on
  a canned log fixture. Ship `tests/test_<tool>_adapter.py` asserting parsed
  Metrics from a fixture.

## Scoring contract (L-D)

- `scoring.verifier.run_verifier(task_dir, workspace_dir) -> (bool, list[VerifierCheck])`
  Runs the task's `verify.py` with CWD = finished workspace; the script prints
  one JSON object `{"checks": [{"name","passed","detail"}], "passed": bool}` and
  exits 0/1. Return aggregated pass + checks.
- `scoring.judge.judge(rubric_text, prompt, output_text, model, invoke) -> JudgeScores`
  Blind to tool identity. Returns 1-5 scores + rationale.

## Task format (L-E)

```
tasks/<id>/
  task.yaml      # id, title, prompt, category, difficulty, timeout_s, tags
  workspace/     # seed files copied into each sandbox (may be empty)
  verify.py      # CWD=finished workspace; prints {"checks":[...],"passed":bool}; exit 0/1
  rubric.md      # criteria for the LLM judge
```
Categories: `codegen`, `multifile_feature`, `bugfix`, `refactor`, `research`.

## Runner contract (L-H)

`runner.py` builds the matrix from `config.yaml`, loads adapters by dotted path
(`module:Class`), and per cell: `sandbox.provision` -> `adapter.run` (timed,
timeout) -> `adapter.collect_metrics` -> `verifier` -> `judge` -> write
`results/<run_id>/<tool>/<task>/trial<n>.json`. Resumable (skip existing).
Then call `report.aggregate.build(run_dir) -> leaderboard.json`.
