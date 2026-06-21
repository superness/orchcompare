"""Lane L-F — aggregation.

Reads every per-cell RunRecord under a run directory and emits a single
`leaderboard.json` whose shape is frozen in `docs/leaderboard.schema.json`.

Entry points:
    build(run_dir, weights=None, config_snapshot=None) -> dict
    write(run_dir, out_json="leaderboard.json", out_md="report.md") -> dict
    python -m report.aggregate <run_dir>

Design notes (documented choices the spec asks us to pin down):

* success_rate_stdev: population stdev (statistics.pstdev) over the PER-TASK
  success means for the tool. Each task contributes one number = mean of its
  trials' 0/1 verifier_pass. This measures cross-task consistency rather than
  raw per-trial noise. (If a tool has a single task it is 0.0.)

* OrchScore (0-100 composite). For each of the four components we build a
  per-tool raw value, normalize it across tools to [0,1] (min-max; if all tools
  share a value, everyone gets 0.5 so the component is neutral), then take the
  weighted average using the config weights (success, cost_efficiency, latency,
  orchestration) renormalized to sum to 1, and multiply by 100.
    - success         = success_rate (already 0..1, used directly; no min-max).
    - cost_efficiency = inverse of cost_per_success, min-max normalized so the
      cheapest-per-success tool scores 1.0. Tools with no cost data (None) get
      the neutral 0.5.
    - latency         = inverse of wall_clock_s_mean, min-max normalized so the
      fastest tool scores 1.0. Tools with no latency data get neutral 0.5.
    - orchestration   = blend of the orchestration profile. Each of the five
      profile means (subagents_spawned, max_depth, parallel_peak, tool_calls,
      retries) is min-max normalized across tools (more = richer); per tool we
      average whichever sub-metrics are present. Tools with all-None get 0.5.

* Pareto frontier axes: (cost_usd_mean ASC, success_rate DESC). A tool is on the
  frontier if no other tool is at least as cheap AND at least as successful with
  a strict improvement on one axis. Tools missing cost data are excluded from
  frontier membership (set False) since one axis is undefined.
"""
from __future__ import annotations

import json
import os
import statistics
from collections import Counter, defaultdict
from typing import Optional

from core.schema import RunRecord
from core.sandbox import utcnow_iso

SCHEMA_VERSION = "1.0.0"

# Default OrchScore weights if config does not supply them.
DEFAULT_WEIGHTS = {
    "success": 0.45,
    "cost_efficiency": 0.20,
    "latency": 0.15,
    "orchestration": 0.20,
}

_ORCH_FIELDS = ("subagents_spawned", "max_depth", "parallel_peak", "tool_calls", "retries")


# --------------------------------------------------------------------------- #
# loading
# --------------------------------------------------------------------------- #
def _load_records(run_dir: str) -> list[RunRecord]:
    """Recursively load results/<run_id>/<tool>/<task>/trial*.json records."""
    records: list[RunRecord] = []
    for root, _dirs, files in os.walk(run_dir):
        for name in files:
            if not name.endswith(".json"):
                continue
            # Only pick up trial files; skip a stray leaderboard.json etc.
            if not (name.startswith("trial") or name.endswith(".trial.json")):
                # Heuristic: trial files live under <tool>/<task>/; require
                # the filename to look like a trial record. Be lenient and
                # try to load; if it lacks identity fields, skip it.
                pass
            path = os.path.join(root, name)
            try:
                rec = RunRecord.load(path)
            except Exception:
                continue
            # Must carry identity to be a real cell record.
            if not rec.tool or not rec.task_id:
                continue
            records.append(rec)
    return records


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #
def _mean(vals: list[float]) -> Optional[float]:
    vals = [v for v in vals if v is not None]
    return sum(vals) / len(vals) if vals else None


def _median(vals: list[float]) -> Optional[float]:
    vals = [v for v in vals if v is not None]
    return statistics.median(vals) if vals else None


def _minmax(raw: dict[str, Optional[float]]) -> dict[str, float]:
    """Min-max normalize a {tool: value} map to [0,1].

    None values -> neutral 0.5. If every present value is equal (or only one
    tool has data), all present tools get 0.5 (component carries no signal).
    """
    present = {k: v for k, v in raw.items() if v is not None}
    out: dict[str, float] = {}
    if not present:
        return {k: 0.5 for k in raw}
    lo = min(present.values())
    hi = max(present.values())
    span = hi - lo
    for k in raw:
        v = raw[k]
        if v is None:
            out[k] = 0.5
        elif span == 0:
            out[k] = 0.5
        else:
            out[k] = (v - lo) / span
    return out


# --------------------------------------------------------------------------- #
# per-tool aggregation
# --------------------------------------------------------------------------- #
def _tool_summary(tool: str, recs: list[RunRecord]) -> dict:
    """Aggregate all trial records for one tool into a tools[] entry (minus the
    cross-tool fields orch_score / rank / on_pareto_frontier, filled later)."""
    # group by task for per-task success means
    by_task: dict[str, list[RunRecord]] = defaultdict(list)
    for r in recs:
        by_task[r.task_id].append(r)

    passes = [1.0 if r.verifier_pass else 0.0 for r in recs]
    success_rate = sum(passes) / len(passes) if passes else 0.0
    n_success = int(sum(1 for r in recs if r.verifier_pass))

    # stdev over per-task success means (documented choice)
    per_task_means = [
        sum(1.0 if r.verifier_pass else 0.0 for r in trs) / len(trs)
        for trs in by_task.values()
        if trs
    ]
    success_rate_stdev = statistics.pstdev(per_task_means) if len(per_task_means) > 1 else 0.0

    judge_vals = [r.judge.mean for r in recs if r.judge and r.judge.mean is not None]
    judge_mean = sum(judge_vals) / len(judge_vals) if judge_vals else None

    costs = [r.metrics.cost_usd for r in recs if r.metrics.cost_usd is not None]
    cost_usd_mean = (sum(costs) / len(costs)) if costs else None
    cost_usd_total = sum(costs) if costs else None

    if cost_usd_total and cost_usd_total > 0:
        success_per_dollar = n_success / cost_usd_total
        cost_per_success = (cost_usd_total / n_success) if n_success > 0 else None
    else:
        success_per_dollar = None
        cost_per_success = None

    wall = [r.metrics.wall_clock_s for r in recs if r.metrics.wall_clock_s is not None]
    wall_clock_s_mean = _mean(wall)
    wall_clock_s_median = _median(wall)

    ttfa = [r.metrics.time_to_first_action_s for r in recs
            if r.metrics.time_to_first_action_s is not None]
    ttfa_s_mean = _mean(ttfa)

    orchestration = {}
    for f in _ORCH_FIELDS:
        vals = [getattr(r.metrics, f) for r in recs if getattr(r.metrics, f) is not None]
        orchestration[f] = _mean(vals)

    failure_breakdown = Counter(r.failure_class for r in recs if r.failure_class)

    # identity: take from the most recent record carrying each field
    tool_version = ""
    model_reported = ""
    for r in recs:
        if r.tool_version:
            tool_version = r.tool_version
        if r.metrics.model_reported:
            model_reported = r.metrics.model_reported

    return {
        "tool": tool,
        "tool_version": tool_version,
        "model_reported": model_reported,
        "trials": len(recs),
        "success_rate": success_rate,
        "success_rate_stdev": success_rate_stdev,
        "judge_mean": judge_mean,
        "cost_usd_mean": cost_usd_mean,
        "cost_usd_total": cost_usd_total,
        "success_per_dollar": success_per_dollar,
        "cost_per_success": cost_per_success,
        "wall_clock_s_mean": wall_clock_s_mean,
        "wall_clock_s_median": wall_clock_s_median,
        "ttfa_s_mean": ttfa_s_mean,
        "orchestration": orchestration,
        "failure_breakdown": dict(failure_breakdown),
        # filled by cross-tool passes:
        "orch_score": 0.0,
        "rank": 0,
        "on_pareto_frontier": False,
        # private scratch (popped before return):
        "_n_success": n_success,
    }


# --------------------------------------------------------------------------- #
# OrchScore
# --------------------------------------------------------------------------- #
def _compute_orch_scores(tools: list[dict], weights: dict) -> None:
    """Fill tools[i]['orch_score'] in place (0..100)."""
    keys = [t["tool"] for t in tools]
    by_key = {t["tool"]: t for t in tools}

    # success: used directly (already 0..1)
    success_n = {k: by_key[k]["success_rate"] for k in keys}

    # cost_efficiency: inverse cost_per_success, normalized (cheaper = better)
    inv_cost = {}
    for k in keys:
        cps = by_key[k]["cost_per_success"]
        inv_cost[k] = (1.0 / cps) if (cps is not None and cps > 0) else None
    cost_n = _minmax(inv_cost)

    # latency: inverse wall_clock_s_mean, normalized (faster = better)
    inv_lat = {}
    for k in keys:
        w = by_key[k]["wall_clock_s_mean"]
        inv_lat[k] = (1.0 / w) if (w is not None and w > 0) else None
    lat_n = _minmax(inv_lat)

    # orchestration: per-subfield min-max, then per-tool average of present ones
    field_norm = {}
    for f in _ORCH_FIELDS:
        raw = {k: by_key[k]["orchestration"].get(f) for k in keys}
        field_norm[f] = _minmax(raw)
    orch_n = {}
    for k in keys:
        present = [field_norm[f][k] for f in _ORCH_FIELDS
                   if by_key[k]["orchestration"].get(f) is not None]
        orch_n[k] = (sum(present) / len(present)) if present else 0.5

    # renormalize weights to sum 1
    w = {
        "success": float(weights.get("success", 0.0)),
        "cost_efficiency": float(weights.get("cost_efficiency", 0.0)),
        "latency": float(weights.get("latency", 0.0)),
        "orchestration": float(weights.get("orchestration", 0.0)),
    }
    wsum = sum(w.values()) or 1.0
    w = {k: v / wsum for k, v in w.items()}

    for k in keys:
        score = (
            w["success"] * success_n[k]
            + w["cost_efficiency"] * cost_n[k]
            + w["latency"] * lat_n[k]
            + w["orchestration"] * orch_n[k]
        )
        by_key[k]["orch_score"] = round(score * 100.0, 2)


# --------------------------------------------------------------------------- #
# Pareto frontier — axes: (cost_usd_mean ASC, success_rate DESC)
# --------------------------------------------------------------------------- #
def _mark_pareto(tools: list[dict]) -> None:
    eligible = [t for t in tools if t["cost_usd_mean"] is not None]
    for t in tools:
        t["on_pareto_frontier"] = False
    for t in eligible:
        c, s = t["cost_usd_mean"], t["success_rate"]
        dominated = False
        for o in eligible:
            if o is t:
                continue
            oc, os_ = o["cost_usd_mean"], o["success_rate"]
            # o dominates t if o is no worse on both and strictly better on one
            if oc <= c and os_ >= s and (oc < c or os_ > s):
                dominated = True
                break
        t["on_pareto_frontier"] = not dominated


# --------------------------------------------------------------------------- #
# matrix
# --------------------------------------------------------------------------- #
def _build_matrix(records: list[RunRecord]) -> list[dict]:
    by_cell: dict[tuple[str, str], list[RunRecord]] = defaultdict(list)
    for r in records:
        by_cell[(r.tool, r.task_id)].append(r)

    matrix = []
    for (tool, task_id), recs in sorted(by_cell.items()):
        passes = [1.0 if r.verifier_pass else 0.0 for r in recs]
        success_rate = sum(passes) / len(passes) if passes else 0.0
        judge_mean = _mean([r.judge.mean for r in recs if r.judge and r.judge.mean is not None])
        cost_usd_mean = _mean([r.metrics.cost_usd for r in recs if r.metrics.cost_usd is not None])
        wall_clock_s_mean = _mean(
            [r.metrics.wall_clock_s for r in recs if r.metrics.wall_clock_s is not None]
        )
        failure_breakdown = dict(Counter(r.failure_class for r in recs if r.failure_class))
        sample_rationale = ""
        for r in recs:
            if r.judge and r.judge.rationale:
                sample_rationale = r.judge.rationale
                break
        matrix.append({
            "tool": tool,
            "task_id": task_id,
            "trials": len(recs),
            "success_rate": success_rate,
            "judge_mean": judge_mean,
            "cost_usd_mean": cost_usd_mean,
            "wall_clock_s_mean": wall_clock_s_mean,
            "failure_breakdown": failure_breakdown,
            "sample_rationale": sample_rationale,
        })
    return matrix


# --------------------------------------------------------------------------- #
# tasks catalogue
# --------------------------------------------------------------------------- #
def _load_task_meta(task_id: str, repo_root: str) -> Optional[dict]:
    """Read tasks/<id>/task.yaml if present; return None on any problem."""
    path = os.path.join(repo_root, "tasks", task_id, "task.yaml")
    if not os.path.isfile(path):
        return None
    try:
        import yaml  # PyYAML is a declared dep
        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        return {
            "task_id": str(data.get("id", task_id)),
            "title": str(data.get("title", task_id)),
            "category": str(data.get("category", "unknown")),
            "difficulty": str(data.get("difficulty", "unknown")),
        }
    except Exception:
        return None


def _build_tasks(records: list[RunRecord], repo_root: str) -> list[dict]:
    task_ids = sorted({r.task_id for r in records})
    out = []
    for tid in task_ids:
        meta = _load_task_meta(tid, repo_root)
        if meta is None:
            meta = {
                "task_id": tid,
                "title": tid,
                "category": "unknown",
                "difficulty": "unknown",
            }
        out.append(meta)
    return out


# --------------------------------------------------------------------------- #
# build
# --------------------------------------------------------------------------- #
def build(run_dir: str, weights: dict | None = None,
          config_snapshot: dict | None = None) -> dict:
    """Aggregate a run directory into a leaderboard dict matching the schema."""
    run_dir = os.path.abspath(run_dir)
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    records = _load_records(run_dir)

    # resolve weights: explicit arg > config_snapshot > default
    if weights is None:
        if config_snapshot and isinstance(config_snapshot.get("weights"), dict):
            weights = config_snapshot["weights"]
        else:
            weights = DEFAULT_WEIGHTS
    # the weights actually used (renormalized to sum 1 for transparency)
    raw_w = {
        "success": float(weights.get("success", 0.0)),
        "cost_efficiency": float(weights.get("cost_efficiency", 0.0)),
        "latency": float(weights.get("latency", 0.0)),
        "orchestration": float(weights.get("orchestration", 0.0)),
    }
    wsum = sum(raw_w.values()) or 1.0
    weights_used = {k: round(v / wsum, 6) for k, v in raw_w.items()}

    # per-tool
    by_tool: dict[str, list[RunRecord]] = defaultdict(list)
    for r in records:
        by_tool[r.tool].append(r)
    tools = [_tool_summary(t, recs) for t, recs in by_tool.items()]

    # cross-tool passes
    _compute_orch_scores(tools, weights)
    _mark_pareto(tools)

    # sort desc by orch_score (stable tiebreak: success_rate desc, tool name)
    tools.sort(key=lambda t: (-t["orch_score"], -t["success_rate"], t["tool"]))
    for i, t in enumerate(tools, start=1):
        t["rank"] = i
        t.pop("_n_success", None)

    matrix = _build_matrix(records)
    tasks = _build_tasks(records, repo_root)

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": utcnow_iso(),
        "run_id": os.path.basename(run_dir.rstrip(os.sep)),
        "weights": weights_used,
        "tools": tools,
        "tasks": tasks,
        "matrix": matrix,
    }


# --------------------------------------------------------------------------- #
# report.md
# --------------------------------------------------------------------------- #
def _fmt(v, nd=3, dollar=False):
    if v is None:
        return "—"
    if dollar:
        return f"${v:.4f}"
    if isinstance(v, float):
        return f"{v:.{nd}f}"
    return str(v)


def _render_markdown(lb: dict) -> str:
    lines = []
    lines.append(f"# orchcompare leaderboard — run `{lb['run_id']}`")
    lines.append("")
    lines.append(f"Generated: {lb['generated_at']}  ·  schema v{lb['schema_version']}")
    lines.append("")
    w = lb.get("weights", {})
    lines.append(
        "OrchScore weights (renormalized to sum 1): "
        f"success={_fmt(w.get('success'))}, "
        f"cost_efficiency={_fmt(w.get('cost_efficiency'))}, "
        f"latency={_fmt(w.get('latency'))}, "
        f"orchestration={_fmt(w.get('orchestration'))}."
    )
    lines.append("")
    lines.append("## Ranked tools")
    lines.append("")
    lines.append(
        "| Rank | Tool | OrchScore | Success | Judge | Cost/run | $/success | "
        "Wall s | Pareto |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---|")
    for t in lb["tools"]:
        lines.append(
            f"| {t['rank']} | {t['tool']} | {_fmt(t['orch_score'], 2)} | "
            f"{_fmt(t['success_rate'])} | {_fmt(t['judge_mean'], 2)} | "
            f"{_fmt(t['cost_usd_mean'], dollar=True)} | "
            f"{_fmt(t['cost_per_success'], dollar=True)} | "
            f"{_fmt(t['wall_clock_s_mean'], 1)} | "
            f"{'★' if t['on_pareto_frontier'] else ''} |"
        )
    lines.append("")
    lines.append(
        "Pareto frontier axes: **cost_usd_mean (ascending)** vs "
        "**success_rate (descending)**; ★ marks non-dominated tools."
    )
    lines.append("")
    lines.append("## Fairness ledger")
    lines.append("")
    lines.append(
        "Each tool is compared *as configured*. Dollar costs are computed from "
        "list prices in `core.pricing` applied consistently to every tool's "
        "reported token counts; tools that expose no token/cost data show `—` "
        "and are treated neutrally in the cost component of OrchScore."
    )
    lines.append("")
    lines.append("| Tool | Reported model | Tool version | Trials |")
    lines.append("|---|---|---|---|")
    for t in lb["tools"]:
        lines.append(
            f"| {t['tool']} | {t.get('model_reported') or '—'} | "
            f"{t.get('tool_version') or '—'} | {t['trials']} |"
        )
    lines.append("")
    lines.append("## Tasks")
    lines.append("")
    lines.append("| Task | Title | Category | Difficulty |")
    lines.append("|---|---|---|---|")
    for tk in lb["tasks"]:
        lines.append(
            f"| {tk['task_id']} | {tk.get('title', '')} | "
            f"{tk.get('category', '')} | {tk.get('difficulty', '')} |"
        )
    lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# write
# --------------------------------------------------------------------------- #
def write(run_dir: str, out_json: str = "leaderboard.json",
          out_md: str = "report.md", weights: dict | None = None,
          config_snapshot: dict | None = None) -> dict:
    """Build the leaderboard and write JSON (to repo root AND run_dir) + report.md."""
    lb = build(run_dir, weights=weights, config_snapshot=config_snapshot)
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    run_dir = os.path.abspath(run_dir)

    payload = json.dumps(lb, indent=2)

    # leaderboard.json -> repo root AND run_dir
    for base in (repo_root, run_dir):
        p = os.path.join(base, out_json)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(payload)

    # report.md -> run_dir (primary human artifact for the run)
    md = _render_markdown(lb)
    with open(os.path.join(run_dir, out_md), "w", encoding="utf-8") as fh:
        fh.write(md)
    # also mirror report.md at repo root for convenience
    with open(os.path.join(repo_root, out_md), "w", encoding="utf-8") as fh:
        fh.write(md)

    return lb


# --------------------------------------------------------------------------- #
# __main__
# --------------------------------------------------------------------------- #
def _main(argv: list[str]) -> int:
    if not argv:
        print("usage: python -m report.aggregate <run_dir>")
        return 2
    run_dir = argv[0]
    if not os.path.isdir(run_dir):
        print(f"error: run_dir not found: {run_dir}")
        return 2
    lb = write(run_dir)
    print(f"wrote leaderboard.json ({len(lb['tools'])} tools, "
          f"{len(lb['tasks'])} tasks, {len(lb['matrix'])} matrix cells) "
          f"for run {lb['run_id']}")
    return 0


if __name__ == "__main__":
    import sys
    raise SystemExit(_main(sys.argv[1:]))
