"""Dispatch the orchcompare build to the Overmind board (:9200) as a DAG.

FOUNDATION (L0) is already built + committed; it is the frozen contract. This
posts the 7 parallel lanes + the runner + a depends_on-gated CHECKPOINT so the
local army can build them in parallel without conflicts (disjoint subdirs).

ASCII-only bodies (the board rejects unicode via JSON). Run:  python post_orchcompare_dag.py
"""
import json
import urllib.request

BASE = "http://localhost:9200"
PROJECT = r"C:\github\orchcompare"
POSTER = "claude-orchcompare"


def board(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=15))


def post(title, detail, tags, depends_on=None):
    item = board("POST", "/board", {
        "title": title,
        "detail": detail,
        "tags": tags,
        "posted_by": POSTER,
        "depends_on": depends_on or [],
    })["item"]
    print("posted", item["id"], title)
    return item["id"]


COMMON = (
    "Project: " + PROJECT + " (git repo, branch master). FOUNDATION is built and frozen.\n"
    "READ docs/CONTRACT.md and docs/leaderboard.schema.json FIRST. Build ONLY your lane's\n"
    "subdir (disjoint - no conflicts). Do NOT modify core/ or adapters/base.py.\n"
    "Work in a worktree, commit, open a PR (gh pr create --fill --base master). Do NOT merge.\n"
    "Reply on this board item with your PR link, then mark it done.\n\nLANE TASK:\n"
)

LANES = [
    ("L-A: Claude+superpowers adapter",
     "adapters/claude_superpowers.py + tests/fixtures/claude/session.jsonl + tests/test_claude_adapter.py.\n"
     "run(): invoke `claude -p \"<prompt>\" --add-dir <workspace> --permission-mode bypassPermissions\n"
     "--allowed-tools=all`, capture the session .jsonl (newest under ~/.claude/projects/<encoded ws>/).\n"
     "collect_metrics(): parse jsonl for tokens_in/out/cache, cost via core.pricing, tool_calls,\n"
     "and subagent count/depth (Task tool invocations / agentId). Pure parse, unit-tested on fixture.",
     ["build", "adapter", "claude"]),

    ("L-B: localllm-abuddi adapter",
     "adapters/localllm_abuddi.py + fixtures + test. POST /sessions then POST /sessions/{id}/chat\n"
     "(SSE) at http://localhost:8000; set task workingDirectory to the sandbox. Consume stream,\n"
     "count `subagent` events (phase start/spawned/done) -> subagents_spawned/max_depth/parallel_peak,\n"
     "read final `done` event usage -> tokens. Confirm exact fields vs C:\\github\\localllm-abuddi\\server.py\n"
     "(see /maestro/dispatch and /abuddi/score too). collect_metrics() pure over a saved event log.",
     ["build", "adapter", "localllm"]),

    ("L-C: OpenHands adapter",
     "adapters/openhands.py + fixtures + test. Install OpenHands locally (pip or Docker). run():\n"
     "headless invocation with the sandbox mounted as the workspace. collect_metrics(): parse the\n"
     "trajectory/event-log JSON for steps->tool_calls and token usage->cost. Confirm entrypoint +\n"
     "log path for the installed version; document required setup in a module docstring.",
     ["build", "adapter", "openhands"]),

    ("L-D: Scoring (verifier + judge)",
     "scoring/verifier.py + scoring/judge.py + tests. verifier.run_verifier(task_dir, workspace_dir)\n"
     "runs the task's verify.py (CWD=finished workspace), parses {\"checks\":[...],\"passed\":bool},\n"
     "returns (bool, list[VerifierCheck]). judge.judge(rubric, prompt, output, model, invoke) calls the\n"
     "fixed judge model (claude -p or anthropic api), BLIND to tool identity, returns JudgeScores\n"
     "(correctness/completeness/quality 1-5 + rationale). Unit-test both on fixtures.",
     ["build", "scoring"]),

    ("L-E: Task suite (8-12 tasks)",
     "tasks/<id>/{task.yaml,workspace/,verify.py,rubric.md}. ~8-12 tasks across categories codegen,\n"
     "multifile_feature, bugfix, refactor, research, in 3 difficulty tiers. Include a trivial `smoke`\n"
     "task (e.g. write hello.py printing a token) for fast end-to-end checks. Each verify.py prints\n"
     "{\"checks\":[{name,passed,detail}],\"passed\":bool} and exits 0/1. Keep prompts tool-agnostic.",
     ["build", "tasks"]),

    ("L-F: Aggregation + report",
     "report/aggregate.py: build(run_dir) reads results/<run>/**/trial*.json (RunRecord), computes\n"
     "per-tool + per tool-x-task stats (success_rate K/N, stdev, judge_mean, cost means,\n"
     "success_per_dollar, cost_per_success, wall-clock mean/median), the OrchScore composite (weights\n"
     "from config), Pareto frontier flags, failure_breakdown. Emit leaderboard.json EXACTLY matching\n"
     "docs/leaderboard.schema.json + a human report.md. Unit-test on synthetic RunRecords.",
     ["build", "report"]),

    ("L-G: Leaderboard UI",
     "ui/index.html + ui/app.js + ui/style.css + serve.py. Static SPA reading leaderboard.json\n"
     "(shape = docs/leaderboard.schema.json): sortable ranked table (OrchScore), per-tool radar chart\n"
     "(orchestration profile), cost-vs-success scatter w/ Pareto frontier, per tool-x-task drill-down\n"
     "with judge rationale + failure class. Vanilla JS + Chart.js via CDN, no build step. serve.py\n"
     "hosts ui/ + leaderboard.json on :8090.",
     ["build", "ui"]),
]

RUNNER = (
    "runner.py: build the tool x task x trial matrix from config.yaml. Load adapters by dotted path\n"
    "(module:Class). Per cell: core.sandbox.provision -> adapter.run (wall-clock timed + hard timeout)\n"
    "-> adapter.collect_metrics -> scoring.verifier -> scoring.judge -> assemble RunRecord -> write\n"
    "results/<run_id>/<tool>/<task>/trial<n>.json. Bounded concurrency (config), RESUMABLE (skip cells\n"
    "whose record exists), log dropped/timed-out cells explicitly. Then call report.aggregate.build.\n"
    "Provide --tools/--tasks/--trials CLI overrides. Depends on adapters + scoring + sandbox.")

CHECKPOINT = (
    "Integration: run the full matrix (python runner.py --config config.yaml), confirm leaderboard.json\n"
    "validates against docs/leaderboard.schema.json, confirm the UI renders table+radar+scatter, write\n"
    "the fairness ledger (each tool's model + price) into report.md and README. Operator-gated review.")


def main():
    l0 = post("L0: Foundation (DONE - reference only)",
              "Frozen contract built + committed at " + PROJECT + ". core/, adapters/base.py, config.yaml,\n"
              "docs/CONTRACT.md, docs/leaderboard.schema.json. Lanes below build against it.",
              ["foundation", "done"])
    # mark the reference lane done immediately so gating math is clean
    board("POST", "/board/%s/done" % l0, {})

    lane_ids = []
    for title, task, tags in LANES:
        lane_ids.append(post(title, COMMON + task, tags, depends_on=[l0]))

    # runner depends on the three adapters + scoring (indices 0,1,2,3)
    adapter_and_scoring = [lane_ids[0], lane_ids[1], lane_ids[2], lane_ids[3]]
    runner_id = post("L-H: Runner (matrix)", COMMON + RUNNER, ["build", "runner"],
                     depends_on=adapter_and_scoring)

    # checkpoint gated on ALL lanes + runner
    post("CHECKPOINT: full run + leaderboard + fairness review",
         COMMON + CHECKPOINT, ["checkpoint"],
         depends_on=lane_ids + [runner_id])

    print("\nDAG posted: 7 lanes + runner + checkpoint, gated on foundation.")


if __name__ == "__main__":
    main()
