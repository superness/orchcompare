# orchcompare leaderboard — run `run-test-001`

Generated: 2026-06-21T02:45:22.908795+00:00  ·  schema v1.0.0

OrchScore weights (renormalized to sum 1): success=0.450, cost_efficiency=0.200, latency=0.150, orchestration=0.200.

## Ranked tools

| Rank | Tool | OrchScore | Success | Judge | Cost/run | $/success | Wall s | Pareto |
|---|---|---|---|---|---|---|---|---|
| 1 | toolA | 53.75 | 0.750 | 3.75 | $0.1500 | $0.2000 | 25.0 | ★ |
| 2 | toolB | 46.25 | 0.250 | 1.75 | $0.0150 | $0.0600 | 9.5 | ★ |

Pareto frontier axes: **cost_usd_mean (ascending)** vs **success_rate (descending)**; ★ marks non-dominated tools.

## Fairness ledger

Each tool is compared *as configured*. Dollar costs are computed from list prices in `core.pricing` applied consistently to every tool's reported token counts; tools that expose no token/cost data show `—` and are treated neutrally in the cost component of OrchScore.

| Tool | Reported model | Tool version | Trials |
|---|---|---|---|
| toolA | claude-sonnet-4-6 | 1.0 | 4 |
| toolB | deepseek-chat | 1.0 | 4 |

## Tasks

| Task | Title | Category | Difficulty |
|---|---|---|---|
| t1 | t1 | unknown | unknown |
| t2 | t2 | unknown | unknown |
