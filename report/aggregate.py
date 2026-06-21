"""report/aggregate.py — Aggregation lane (L-F) for orchcompare.

build(run_dir) scans results/<run_id>/**/trial*.json (RunRecord),
computes per-tool and per-tool-x-task statistics, and emits:
  - leaderboard.json (frozen schema from docs/leaderboard.schema.json)
  - report.md (human-readable summary)

Usage:
    from report.aggregate import build
    build("results/benchmark_001")
"""
from __future__ import annotations

import json
import math
import os
import statistics
from typing import Optional

from core.schema import RunRecord

SCHEMA_VERSION = "1.0.0"

# Default OrchScore weights (mirrors config.yaml).
DEFAULT_WEIGHTS = {
    "success": 0.45,
    "cost_efficiency": 0.20,
    "latency": 0.15,
    "orchestration": 0.20,
}


# ── helpers ──────────────────────────────────────────────────────────

def _discover_records(run_dir: str) -> list[RunRecord]:
    """Walk run_dir, load all trial*.json files as RunRecords."""
    records: list[RunRecord] = []
    if not os.path.isdir(run_dir):
        raise ValueError(f"run_dir not found: {run_dir}")
    for root, _dirs, files in os.walk(run_dir):
        for fn in files:
            if fn.startswith("trial") and fn.endswith(".json"):
                path = os.path.join(root, fn)
                try:
                    records.append(RunRecord.load(path))
                except Exception as exc:
                    # Skip malformed records; log to stderr.
                    import sys
                    print(f"Warning: skipping {path}: {exc}", file=sys.stderr)
    return records


def _safe_mean(values: list[float | None]) -> float | None:
    """Mean of non-None values. Returns None if empty."""
    cleaned = [v for v in values if v is not None]
    return sum(cleaned) / len(cleaned) if cleaned else None


def _safe_stdev(values: list[float | None]) -> float | None:
    """Sample stdev of non-None values. Returns None if <2 values."""
    cleaned = [v for v in values if v is not None]
    if len(cleaned) < 2:
        return None
    return statistics.stdev(cleaned)


def _safe_median(values: list[float | None]) -> float | None:
    """Median of non-None values. Returns None if empty."""
    cleaned = [v for v in values if v is not None]
    if not cleaned:
        return None
    return statistics.median(cleaned)


def _normalize_minmax(
    values: dict[str, float], higher_is_better: bool = True
) -> dict[str, float]:
    """Min-max normalize a dict of {key: value} to [0, 1].

    If all values are equal (max==min), returns 0.5 for all keys.
    If higher_is_better=False, inverts (1-normalized).
    """
    if not values:
        return {}
    vals = list(values.values())
    mn, mx = min(vals), max(vals)
    if mx == mn:
        return {k: 0.5 for k in values}
    result = {}
    for k, v in values.items():
        norm = (v - mn) / (mx - mn)
        if not higher_is_better:
            norm = 1.0 - norm
        result[k] = norm
    return result


# ── per-tool aggregation ─────────────────────────────────────────────

def _tool_stats(
    tool: str, records: list[RunRecord]
) -> dict:
    """Compute all per-tool stats from a list of RunRecords for one tool."""
    n = len(records)
    versions = {r.tool_version for r in records if r.tool_version}
    models = {r.metrics.model_reported for r in records if r.metrics.model_reported}

    # Success: verifier_pass == True
    passes = [r.verifier_pass for r in records if r.verifier_pass is not None]
    k = sum(1 for v in passes if v)
    success_rate = k / n if n else 0.0
    success_rate_values = [1.0 if r.verifier_pass else 0.0 for r in records if r.verifier_pass is not None]
    success_rate_stdev = _safe_stdev(success_rate_values)

    # Judge scores
    judge_means = [r.judge.mean for r in records if r.judge and r.judge.mean is not None]
    judge_mean = _safe_mean(judge_means)

    # Cost
    costs = [r.metrics.cost_usd for r in records if r.metrics and r.metrics.cost_usd is not None]
    cost_usd_mean = _safe_mean(costs)
    cost_usd_total = sum(costs) if costs else None

    # Efficiency
    if cost_usd_mean is not None and cost_usd_mean > 0:
        success_per_dollar = success_rate / cost_usd_mean
        cost_per_success = (sum(costs) / k) if k > 0 else None
    else:
        success_per_dollar = None
        cost_per_success = None

    # Wall clock
    wcs = [r.metrics.wall_clock_s for r in records if r.metrics and r.metrics.wall_clock_s is not None]
    wall_clock_s_mean = _safe_mean(wcs)
    wall_clock_s_median = _safe_median(wcs)

    # TTFA
    ttfas = [r.metrics.time_to_first_action_s for r in records if r.metrics and r.metrics.time_to_first_action_s is not None]
    ttfa_s_mean = _safe_mean(ttfas)

    # Orchestration (means across trials)
    orchestration = {
        "subagents_spawned": _safe_mean([r.metrics.subagents_spawned for r in records]),
        "max_depth": _safe_mean([r.metrics.max_depth for r in records]),
        "parallel_peak": _safe_mean([r.metrics.parallel_peak for r in records]),
        "tool_calls": _safe_mean([r.metrics.tool_calls for r in records]),
        "retries": _safe_mean([r.metrics.retries for r in records]),
    }

    # Failure breakdown
    failure_breakdown: dict[str, int] = {}
    for r in records:
        fc = r.failure_class or "ok"
        failure_breakdown[fc] = failure_breakdown.get(fc, 0) + 1

    return {
        "tool": tool,
        "tool_version": next(iter(versions), ""),
        "model_reported": next(iter(models), ""),
        "trials": n,
        "success_rate": round(success_rate, 6),
        "success_rate_stdev": round(success_rate_stdev, 6) if success_rate_stdev is not None else None,
        "judge_mean": round(judge_mean, 4) if judge_mean is not None else None,
        "cost_usd_mean": round(cost_usd_mean, 6) if cost_usd_mean is not None else None,
        "cost_usd_total": round(cost_usd_total, 6) if cost_usd_total is not None else None,
        "success_per_dollar": round(success_per_dollar, 6) if success_per_dollar is not None else None,
        "cost_per_success": round(cost_per_success, 6) if cost_per_success is not None else None,
        "wall_clock_s_mean": round(wall_clock_s_mean, 4) if wall_clock_s_mean is not None else None,
        "wall_clock_s_median": round(wall_clock_s_median, 4) if wall_clock_s_median is not None else None,
        "ttfa_s_mean": round(ttfa_s_mean, 4) if ttfa_s_mean is not None else None,
        "orchestration": orchestration,
        "failure_breakdown": failure_breakdown,
    }


# ── OrchScore ─────────────────────────────────────────────────────────

def _compute_orchscores(
    tool_stats_list: list[dict], weights: dict[str, float]
) -> list[dict]:
    """Compute OrchScore composities for all tools using provided weights.

    Normalizes each dimension to [0, 1] across tools, then applies weights.
    Returns the tool_stats_list with 'orch_score' and 'rank' added.
    """
    if not tool_stats_list:
        return tool_stats_list

    # Collect raw dimension values per tool
    success_rates: dict[str, float] = {}
    cost_eff: dict[str, float] = {}
    latencies: dict[str, float] = {}
    orch_scores: dict[str, float] = {}

    for ts in tool_stats_list:
        tool = ts["tool"]
        # success: 0-1 already
        success_rates[tool] = ts["success_rate"]
        # cost_efficiency: success_per_dollar (higher=better)
        spd = ts.get("success_per_dollar")
        cost_eff[tool] = spd if spd is not None else 0.0
        # latency: wall_clock_s_mean (lower=better)
        wc = ts.get("wall_clock_s_mean")
        latencies[tool] = wc if wc is not None else 0.0
        # orchestration: average of non-null orchestration sub-metrics
        orch = ts.get("orchestration", {})
        sub_vals = [
            v for v in (
                orch.get("subagents_spawned"),
                orch.get("max_depth"),
                orch.get("parallel_peak"),
                orch.get("tool_calls"),
                orch.get("retries"),
            ) if v is not None
        ]
        orch_scores[tool] = _safe_mean(sub_vals) or 0.0

    # Normalize each dimension to [0, 1]
    norm_success = _normalize_minmax(success_rates, higher_is_better=True)
    norm_cost = _normalize_minmax(cost_eff, higher_is_better=True)
    norm_latency = _normalize_minmax(latencies, higher_is_better=False)
    norm_orch = _normalize_minmax(orch_scores, higher_is_better=True)

    total_weight = sum(weights.values())

    for ts in tool_stats_list:
        tool = ts["tool"]
        raw = (
            weights.get("success", 0) * norm_success.get(tool, 0.5)
            + weights.get("cost_efficiency", 0) * norm_cost.get(tool, 0.5)
            + weights.get("latency", 0) * norm_latency.get(tool, 0.5)
            + weights.get("orchestration", 0) * norm_orch.get(tool, 0.5)
        )
        if total_weight > 0:
            raw = raw / total_weight
        ts["orch_score"] = round(raw * 100, 2)  # 0-100 scale

    # Sort by orch_score descending, assign rank
    tool_stats_list.sort(key=lambda ts: ts["orch_score"], reverse=True)
    for i, ts in enumerate(tool_stats_list):
        ts["rank"] = i + 1

    return tool_stats_list


# ── Pareto frontier ──────────────────────────────────────────────────

def _compute_pareto(tool_stats_list: list[dict]) -> set[str]:
    """Compute Pareto frontier: tools where no other dominates.

    Domination: tool A dominates tool B if A has >= success_rate AND
    <= cost_usd_total (or cost_usd_mean if total is None), strictly
    better in at least one dimension.
    """
    frontier: set[str] = set()
    for ts in tool_stats_list:
        tool = ts["tool"]
        sr_a = ts["success_rate"]
        cost_a = ts.get("cost_usd_total") or ts.get("cost_usd_mean") or float("inf")
        dominated = False
        for other in tool_stats_list:
            if other["tool"] == tool:
                continue
            sr_b = other["success_rate"]
            cost_b = other.get("cost_usd_total") or other.get("cost_usd_mean") or float("inf")
            # B dominates A if B has >= success_rate AND <= cost
            if sr_b >= sr_a and cost_b <= cost_a and (sr_b > sr_a or cost_b < cost_a):
                dominated = True
                break
        if not dominated:
            frontier.add(tool)
    return frontier


# ── per-tool-x-task aggregation ──────────────────────────────────────

def _matrix_cells(records: list[RunRecord]) -> list[dict]:
    """Group records by (tool, task_id) and compute per-cell stats."""
    from collections import defaultdict

    groups: dict[tuple[str, str], list[RunRecord]] = defaultdict(list)
    for r in records:
        groups[(r.tool, r.task_id)].append(r)

    cells: list[dict] = []
    for (tool, task_id), recs in sorted(groups.items()):
        n = len(recs)
        passes = [r.verifier_pass for r in recs if r.verifier_pass is not None]
        k = sum(1 for v in passes if v)
        success_rate = k / n if n else 0.0

        judge_means = [r.judge.mean for r in recs if r.judge and r.judge.mean is not None]
        judge_mean = _safe_mean(judge_means)

        costs = [r.metrics.cost_usd for r in recs if r.metrics and r.metrics.cost_usd is not None]
        cost_usd_mean = _safe_mean(costs)

        wcs = [r.metrics.wall_clock_s for r in recs if r.metrics and r.metrics.wall_clock_s is not None]
        wall_clock_s_mean = _safe_mean(wcs)

        failure_breakdown: dict[str, int] = {}
        for r in recs:
            fc = r.failure_class or "ok"
            failure_breakdown[fc] = failure_breakdown.get(fc, 0) + 1

        # sample_rationale: first non-empty judge rationale
        sample_rationale = ""
        for r in recs:
            if r.judge and r.judge.rationale:
                sample_rationale = r.judge.rationale
                break

        cell = {
            "tool": tool,
            "task_id": task_id,
            "trials": n,
            "success_rate": round(success_rate, 6),
            "judge_mean": round(judge_mean, 4) if judge_mean is not None else None,
            "cost_usd_mean": round(cost_usd_mean, 6) if cost_usd_mean is not None else None,
            "wall_clock_s_mean": round(wall_clock_s_mean, 4) if wall_clock_s_mean is not None else None,
            "failure_breakdown": failure_breakdown,
            "sample_rationale": sample_rationale,
        }
        cells.append(cell)
    return cells


# ── task catalogue ───────────────────────────────────────────────────

def _task_catalogue(records: list[RunRecord]) -> list[dict]:
    """Extract unique task metadata from RunRecords."""
    seen: dict[str, dict] = {}
    for r in records:
        if r.task_id not in seen:
            seen[r.task_id] = {
                "task_id": r.task_id,
                "title": "",
                "category": "",
                "difficulty": "",
            }
        # Optionally enrich from task.yaml if available (future).
        # For now, populate from config_snapshot if present.
        cfg = r.config_snapshot or {}
        task_cfg = cfg.get("task", {}) if isinstance(cfg, dict) else {}
        if not seen[r.task_id]["title"]:
            seen[r.task_id]["title"] = task_cfg.get("title", "")
        if not seen[r.task_id]["category"]:
            seen[r.task_id]["category"] = task_cfg.get("category", "")
        if not seen[r.task_id]["difficulty"]:
            seen[r.task_id]["difficulty"] = task_cfg.get("difficulty", "")
    return sorted(seen.values(), key=lambda t: t["task_id"])


# ── report.md ────────────────────────────────────────────────────────

def _write_report_md(
    path: str,
    run_id: str,
    generated_at: str,
    weights: dict,
    tools: list[dict],
    tasks: list[dict],
    matrix: list[dict],
    total_records: int,
    trials_per_cell: int | None,
) -> None:
    """Write a human-readable Markdown report."""
    lines: list[str] = []
    lines.append("# orchcompare Leaderboard Report")
    lines.append("")
    lines.append(f"**Run ID:** {run_id}")
    lines.append(f"**Generated at:** {generated_at}")
    lines.append(f"**Total trial records:** {total_records}")
    if trials_per_cell:
        lines.append(f"**Trials per cell:** {trials_per_cell}")
    lines.append("")
    lines.append("---")
    lines.append("")

    # Weights
    lines.append("## OrchScore Weights")
    lines.append("")
    lines.append("| Component | Weight |")
    lines.append("|-----------|--------|")
    for k in ("success", "cost_efficiency", "latency", "orchestration"):
        w = weights.get(k, 0)
        lines.append(f"| {k.replace('_', ' ').title()} | {w:.2f} |")
    lines.append("")
    lines.append("---")
    lines.append("")

    # Leaderboard table
    lines.append("## Leaderboard (ranked by OrchScore)")
    lines.append("")
    header = "| Rank | Tool | OrchScore | Success Rate | Judge Mean | Cost (total) | Wall Clock |"
    sep = "|------|------|-----------|-------------|------------|--------------|------------|"
    lines.append(header)
    lines.append(sep)
    for ts in tools:
        sr = f"{ts['success_rate']:.1%}" if ts['success_rate'] is not None else "—"
        jm = f"{ts['judge_mean']:.2f}" if ts['judge_mean'] is not None else "—"
        ct = f"${ts['cost_usd_total']:.4f}" if ts['cost_usd_total'] is not None else "—"
        wc = f"{ts['wall_clock_s_mean']:.1f}s" if ts['wall_clock_s_mean'] is not None else "—"
        pf = " 🏆" if ts.get("on_pareto_frontier") else ""
        lines.append(
            f"| {ts['rank']} | {ts['tool']}{pf} | {ts['orch_score']:.1f} | {sr} | {jm} | {ct} | {wc} |"
        )
    lines.append("")
    lines.append("_(🏆 = on Pareto frontier)_")
    lines.append("")
    lines.append("---")
    lines.append("")

    # Pareto frontier detail
    frontier_tools = [ts for ts in tools if ts.get("on_pareto_frontier")]
    if frontier_tools:
        lines.append("## Pareto Frontier")
        lines.append("")
        lines.append("Tools on the efficient frontier (no other tool has higher success **and** lower cost):")
        for ts in frontier_tools:
            sr = f"{ts['success_rate']:.1%}" if ts['success_rate'] is not None else "—"
            ct = f"${ts['cost_usd_total']:.4f}" if ts['cost_usd_total'] is not None else "—"
            lines.append(f"- **{ts['tool']}** — success {sr}, total cost {ct}")
        lines.append("")
        lines.append("---")
        lines.append("")

    # Per-tool detail
    lines.append("## Per-Tool Details")
    lines.append("")
    for ts in tools:
        lines.append(f"### {ts['tool']}")
        lines.append("")
        if ts.get("tool_version"):
            lines.append(f"- **Version:** {ts['tool_version']}")
        if ts.get("model_reported"):
            lines.append(f"- **Model:** {ts['model_reported']}")
        lines.append(f"- **Trials:** {ts['trials']}")
        lines.append(f"- **OrchScore:** {ts['orch_score']:.2f}")
        lines.append(f"- **Success Rate:** {ts['success_rate']:.4f} ({ts['success_rate_stdev']:.4f} stdev)" if ts.get('success_rate_stdev') is not None else f"- **Success Rate:** {ts['success_rate']:.4f}")
        lines.append(f"- **Judge Mean:** {ts['judge_mean']:.2f}" if ts.get('judge_mean') is not None else "- **Judge Mean:** —")
        lines.append(f"- **Cost (mean):** ${ts['cost_usd_mean']:.6f}" if ts.get('cost_usd_mean') is not None else "- **Cost (mean):** —")
        lines.append(f"- **Cost (total):** ${ts['cost_usd_total']:.6f}" if ts.get('cost_usd_total') is not None else "- **Cost (total):** —")
        lines.append(f"- **Success / $:** {ts['success_per_dollar']:.6f}" if ts.get('success_per_dollar') is not None else "- **Success / $:** —")
        lines.append(f"- **Cost / Success:** ${ts['cost_per_success']:.6f}" if ts.get('cost_per_success') is not None else "- **Cost / Success:** —")
        lines.append(f"- **Wall Clock (mean):** {ts['wall_clock_s_mean']:.2f}s" if ts.get('wall_clock_s_mean') is not None else "- **Wall Clock (mean):** —")
        lines.append(f"- **Wall Clock (median):** {ts['wall_clock_s_median']:.2f}s" if ts.get('wall_clock_s_median') is not None else "- **Wall Clock (median):** —")
        lines.append(f"- **TTFA (mean):** {ts['ttfa_s_mean']:.2f}s" if ts.get('ttfa_s_mean') is not None else "- **TTFA (mean):** —")
        lines.append(f"- **On Pareto Frontier:** {'Yes 🏆' if ts.get('on_pareto_frontier') else 'No'}")
        lines.append("")
        # Failure breakdown
        fb = ts.get("failure_breakdown", {})
        if fb:
            lines.append("**Failure Breakdown:**")
            for fc, cnt in sorted(fb.items()):
                lines.append(f"  - {fc}: {cnt}")
            lines.append("")
        # Orchestration
        orch = ts.get("orchestration", {})
        has_orch = any(v is not None for v in orch.values())
        if has_orch:
            lines.append("**Orchestration Profile (means):**")
            for k in ("subagents_spawned", "max_depth", "parallel_peak", "tool_calls", "retries"):
                v = orch.get(k)
                if v is not None:
                    lines.append(f"  - {k.replace('_', ' ').title()}: {v:.2f}")
            lines.append("")

    lines.append("---")
    lines.append("")

    # Per-tool × Task matrix
    lines.append("## Per-Tool × Task Breakdown")
    lines.append("")
    # Group matrix by tool
    from collections import defaultdict
    by_tool: dict[str, list[dict]] = defaultdict(list)
    for cell in matrix:
        by_tool[cell["tool"]].append(cell)
    for tool_name, cells in sorted(by_tool.items()):
        lines.append(f"### {tool_name}")
        lines.append("")
        header = "| Task ID | Trials | Success Rate | Judge Mean | Cost (mean) | Wall Clock |"
        sep = "|---------|--------|-------------|------------|-------------|------------|"
        lines.append(header)
        lines.append(sep)
        for cell in sorted(cells, key=lambda c: c["task_id"]):
            sr = f"{cell['success_rate']:.1%}" if cell['success_rate'] is not None else "—"
            jm = f"{cell['judge_mean']:.2f}" if cell['judge_mean'] is not None else "—"
            ct = f"${cell['cost_usd_mean']:.4f}" if cell['cost_usd_mean'] is not None else "—"
            wc = f"{cell['wall_clock_s_mean']:.1f}s" if cell['wall_clock_s_mean'] is not None else "—"
            lines.append(f"| {cell['task_id']} | {cell['trials']} | {sr} | {jm} | {ct} | {wc} |")
        lines.append("")

    lines.append("---")
    lines.append("")
    lines.append(f"*Report generated by orchcompare report/aggregate.py (schema v{SCHEMA_VERSION})*")

    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


# ── main entry point ─────────────────────────────────────────────────

def build(
    run_dir: str,
    weights: dict[str, float] | None = None,
) -> dict:
    """Build the leaderboard from a run directory.

    Args:
        run_dir: Path to the run results directory (e.g. 'results/run_001').
        weights: OrchScore component weights (defaults to config.yaml values).

    Returns:
        The leaderboard dict (also written to run_dir/leaderboard.json).
    """
    if weights is None:
        weights = dict(DEFAULT_WEIGHTS)

    records = _discover_records(run_dir)
    if not records:
        raise ValueError(f"No trial*.json records found under {run_dir}")

    # Determine run_id from first record (all should share one).
    run_id = records[0].run_id or os.path.basename(os.path.normpath(run_dir))
    generated_at = records[0].ended_at or ""

    # Group by tool
    from collections import defaultdict
    by_tool: dict[str, list[RunRecord]] = defaultdict(list)
    for r in records:
        by_tool[r.tool].append(r)

    # Per-tool stats
    tool_stats_list = [_tool_stats(tool, recs) for tool, recs in sorted(by_tool.items())]

    # OrchScore
    tool_stats_list = _compute_orchscores(tool_stats_list, weights)

    # Pareto frontier
    frontier = _compute_pareto(tool_stats_list)
    for ts in tool_stats_list:
        ts["on_pareto_frontier"] = ts["tool"] in frontier

    # Per-tool × task matrix
    matrix = _matrix_cells(records)

    # Task catalogue
    tasks = _task_catalogue(records)

    # Assemble leaderboard
    leaderboard = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": generated_at or records[-1].started_at or "",
        "run_id": run_id,
        "weights": {k: weights.get(k, 0) for k in ("success", "cost_efficiency", "latency", "orchestration")},
        "tools": tool_stats_list,
        "tasks": tasks,
        "matrix": matrix,
    }

    # Write leaderboard.json
    lb_path = os.path.join(run_dir, "leaderboard.json")
    with open(lb_path, "w", encoding="utf-8") as fh:
        json.dump(leaderboard, fh, indent=2, ensure_ascii=False)
    print(f"Wrote {lb_path}")

    # Write report.md
    total_trials = len(records)
    # Estimate trials per cell (most common N)
    trial_counts = [ts["trials"] for ts in tool_stats_list]
    trials_per_cell = max(set(trial_counts)) if trial_counts else None

    md_path = os.path.join(run_dir, "report.md")
    _write_report_md(
        path=md_path,
        run_id=run_id,
        generated_at=leaderboard["generated_at"],
        weights=weights,
        tools=tool_stats_list,
        tasks=tasks,
        matrix=matrix,
        total_records=total_trials,
        trials_per_cell=trials_per_cell,
    )
    print(f"Wrote {md_path}")

    return leaderboard


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("Usage: python -m report.aggregate <run_dir>")
        sys.exit(1)
    build(sys.argv[1])
