"""Tests for report/aggregate.py — L-F Aggregation lane.

Uses synthetic RunRecords to test statistics computation, OrchScore,
Pareto frontier, leaderboard.json output, and report.md generation.
"""
from __future__ import annotations

import json
import os
import tempfile
from collections import defaultdict

import pytest

from core.schema import RunRecord, Metrics, JudgeScores, VerifierCheck

# Re-import the module under test
from report.aggregate import (
    build,
    _discover_records,
    _tool_stats,
    _compute_orchscores,
    _compute_pareto,
    _matrix_cells,
    _normalize_minmax,
    _safe_mean,
    _safe_stdev,
    _safe_median,
    DEFAULT_WEIGHTS,
)


# ── fixture helpers ──────────────────────────────────────────────────

def make_record(
    tool: str,
    task_id: str,
    trial: int,
    verifier_pass: bool = True,
    failure_class: str = "ok",
    error_text: str = "",
    cost_usd: float | None = 0.01,
    wall_clock_s: float | None = 10.0,
    ttfa_s: float | None = 2.0,
    tokens_in: int | None = 1000,
    tokens_out: int | None = 500,
    tokens_cache: int | None = 100,
    model_reported: str = "claude-sonnet-4-6",
    tool_version: str = "1.0.0",
    judge_correctness: float | None = 4.0,
    judge_completeness: float | None = 3.5,
    judge_quality: float | None = 4.5,
    judge_rationale: str = "Good work.",
    subagents_spawned: int | None = 1,
    max_depth: int | None = 2,
    parallel_peak: int | None = 1,
    tool_calls: int | None = 5,
    retries: int | None = 0,
    run_id: str = "test_run",
    verifier_checks: list[dict] | None = None,
) -> RunRecord:
    """Build a synthetic RunRecord with sensible defaults."""
    return RunRecord(
        tool=tool,
        task_id=task_id,
        trial=trial,
        tool_version=tool_version,
        run_id=run_id,
        started_at="2026-06-20T10:00:00",
        ended_at="2026-06-20T10:05:00",
        verifier_pass=verifier_pass,
        verifier_checks=[VerifierCheck(**c) for c in (verifier_checks or [])],
        judge=JudgeScores(
            correctness=judge_correctness,
            completeness=judge_completeness,
            quality=judge_quality,
            rationale=judge_rationale,
            judge_model="claude-sonnet-4-6",
        ),
        failure_class=failure_class,
        error_text=error_text,
        metrics=Metrics(
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            tokens_cache=tokens_cache,
            cost_usd=cost_usd,
            model_reported=model_reported,
            wall_clock_s=wall_clock_s,
            time_to_first_action_s=ttfa_s,
            subagents_spawned=subagents_spawned,
            max_depth=max_depth,
            parallel_peak=parallel_peak,
            tool_calls=tool_calls,
            retries=retries,
        ),
        config_snapshot={},
    )


def write_records_to_dir(records: list[RunRecord], base_dir: str) -> str:
    """Write RunRecords to a temp run_dir and return the path."""
    for r in records:
        cell_dir = os.path.join(base_dir, r.tool, r.task_id)
        os.makedirs(cell_dir, exist_ok=True)
        path = os.path.join(cell_dir, f"trial{r.trial}.json")
        r.save(path)
    return base_dir


# ── helpers: safe_mean / safe_stdev / safe_median / normalize ────────

class TestHelpers:
    def test_safe_mean(self):
        assert _safe_mean([1.0, 2.0, 3.0]) == 2.0
        assert _safe_mean([None, 2.0, None]) == 2.0
        assert _safe_mean([]) is None
        assert _safe_mean([None]) is None

    def test_safe_stdev(self):
        assert _safe_stdev([1.0, 2.0, 3.0]) == pytest.approx(1.0, rel=1e-3)
        assert _safe_stdev([5.0]) is None
        assert _safe_stdev([]) is None

    def test_safe_median(self):
        assert _safe_median([1.0, 2.0, 3.0]) == 2.0
        assert _safe_median([1.0, 2.0]) == 1.5
        assert _safe_median([]) is None

    def test_normalize_minmax_equal(self):
        result = _normalize_minmax({"a": 5.0, "b": 5.0})
        assert result["a"] == 0.5
        assert result["b"] == 0.5

    def test_normalize_minmax_typical(self):
        result = _normalize_minmax({"a": 10.0, "b": 0.0})
        assert result["a"] == 1.0
        assert result["b"] == 0.0

    def test_normalize_minmax_lower_is_better(self):
        result = _normalize_minmax({"a": 10.0, "b": 0.0}, higher_is_better=False)
        assert result["a"] == 0.0
        assert result["b"] == 1.0


# ── discover_records ─────────────────────────────────────────────────

class TestDiscoverRecords:
    def test_discover_single(self):
        records = [
            make_record("claude", "task1", 0),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            write_records_to_dir(records, tmp)
            found = _discover_records(tmp)
            assert len(found) == 1
            assert found[0].tool == "claude"

    def test_discover_multi_tool_multi_task(self):
        records = [
            make_record("claude", "task1", 0),
            make_record("claude", "task1", 1),
            make_record("claude", "task2", 0),
            make_record("localllm", "task1", 0),
            make_record("localllm", "task2", 0),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            write_records_to_dir(records, tmp)
            found = _discover_records(tmp)
            assert len(found) == 5

    def test_discover_empty_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            found = _discover_records(tmp)
            assert found == []

    def test_discover_nonexistent_dir(self):
        with pytest.raises(ValueError, match="not found"):
            _discover_records("/nonexistent/path")

    def test_discover_ignores_non_trial_json(self):
        records = [make_record("claude", "task1", 0)]
        with tempfile.TemporaryDirectory() as tmp:
            write_records_to_dir(records, tmp)
            # Add a non-trial JSON file
            with open(os.path.join(tmp, "config.json"), "w") as f:
                json.dump({"foo": "bar"}, f)
            found = _discover_records(tmp)
            assert len(found) == 1

    def test_discover_skips_corrupted(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "tool", "task"), exist_ok=True)
            with open(os.path.join(tmp, "tool", "task", "trial0.json"), "w") as f:
                f.write("not json")
            found = _discover_records(tmp)
            assert found == []


# ── tool_stats ───────────────────────────────────────────────────────

class TestToolStats:
    def test_basic_stats(self):
        records = [
            make_record("claude", "task1", 0, verifier_pass=True, cost_usd=0.01, wall_clock_s=10.0),
            make_record("claude", "task1", 1, verifier_pass=True, cost_usd=0.02, wall_clock_s=20.0),
            make_record("claude", "task2", 0, verifier_pass=False, cost_usd=0.015, wall_clock_s=15.0),
        ]
        stats = _tool_stats("claude", records)
        assert stats["tool"] == "claude"
        assert stats["trials"] == 3
        assert stats["success_rate"] == pytest.approx(2 / 3, rel=1e-3)
        assert stats["cost_usd_mean"] == pytest.approx(0.015, rel=1e-3)
        assert stats["cost_usd_total"] == pytest.approx(0.045, rel=1e-3)
        assert stats["wall_clock_s_mean"] == pytest.approx(15.0, rel=1e-3)
        assert stats["wall_clock_s_median"] == pytest.approx(15.0, rel=1e-3)
        assert stats["failure_breakdown"] == {"ok": 3}

    def test_all_fail_same_class(self):
        records = [
            make_record("tool", "t", 0, verifier_pass=False, failure_class="crashed", error_text="OOM"),
            make_record("tool", "t", 1, verifier_pass=False, failure_class="crashed", error_text="OOM"),
        ]
        stats = _tool_stats("tool", records)
        assert stats["success_rate"] == 0.0
        assert stats["failure_breakdown"] == {"crashed": 2}

    def test_mixed_failures(self):
        records = [
            make_record("tool", "t", 0, verifier_pass=True, failure_class="ok"),
            make_record("tool", "t", 1, verifier_pass=False, failure_class="timeout"),
            make_record("tool", "t", 2, verifier_pass=False, failure_class="wrong_output"),
            make_record("tool", "t", 3, verifier_pass=False, failure_class="crashed"),
        ]
        stats = _tool_stats("tool", records)
        assert stats["trials"] == 4
        assert stats["success_rate"] == 0.25
        assert stats["failure_breakdown"] == {"ok": 1, "timeout": 1, "wrong_output": 1, "crashed": 1}

    def test_no_cost_metrics(self):
        records = [
            make_record("tool", "t", 0, cost_usd=None, wall_clock_s=None, ttfa_s=None),
        ]
        stats = _tool_stats("tool", records)
        assert stats["cost_usd_mean"] is None
        assert stats["cost_usd_total"] is None
        assert stats["success_per_dollar"] is None
        assert stats["cost_per_success"] is None
        assert stats["wall_clock_s_mean"] is None
        assert stats["wall_clock_s_median"] is None
        assert stats["ttfa_s_mean"] is None

    def test_zero_cost_per_dollar(self):
        """When success_rate > 0 and cost_usd_mean == 0, success_per_dollar is infinite-ish."""
        records = [
            make_record("tool", "t", 0, verifier_pass=True, cost_usd=0.0),
        ]
        stats = _tool_stats("tool", records)
        # cost_usd_mean = 0.0, so we don't compute success_per_dollar
        assert stats["cost_usd_mean"] == 0.0
        assert stats["success_per_dollar"] is None

    def test_success_rate_stdev(self):
        records = [
            make_record("tool", "t", 0, verifier_pass=True),
            make_record("tool", "t", 1, verifier_pass=True),
            make_record("tool", "t", 2, verifier_pass=False),
        ]
        stats = _tool_stats("tool", records)
        assert stats["success_rate_stdev"] is not None
        assert stats["success_rate_stdev"] > 0

    def test_all_success_no_stdev(self):
        """Only 1 trial -> stdev is None."""
        records = [make_record("tool", "t", 0, verifier_pass=True)]
        stats = _tool_stats("tool", records)
        assert stats["success_rate_stdev"] is None

    def test_judge_mean(self):
        records = [
            make_record("tool", "t", 0, judge_correctness=5.0, judge_completeness=4.0, judge_quality=3.0),
            make_record("tool", "t", 1, judge_correctness=4.0, judge_completeness=4.0, judge_quality=4.0),
        ]
        stats = _tool_stats("tool", records)
        # Trial 0 mean = (5+4+3)/3 = 4.0, Trial 1 mean = 4.0, overall = 4.0
        assert stats["judge_mean"] == pytest.approx(4.0, rel=1e-3)

    def test_all_judge_none(self):
        records = [
            make_record("tool", "t", 0, judge_correctness=None, judge_completeness=None, judge_quality=None),
        ]
        stats = _tool_stats("tool", records)
        assert stats["judge_mean"] is None


# ── OrchScore ────────────────────────────────────────────────────────

class TestOrchScore:
    def test_basic_ranking(self):
        """Tool A has higher success and lower cost -> higher OrchScore."""
        tools = [
            {
                "tool": "A",
                "success_rate": 0.9,
                "success_per_dollar": 90.0,
                "wall_clock_s_mean": 10.0,
                "orchestration": {"subagents_spawned": 2, "max_depth": 3, "parallel_peak": 1, "tool_calls": 10, "retries": 0},
            },
            {
                "tool": "B",
                "success_rate": 0.5,
                "success_per_dollar": 10.0,
                "wall_clock_s_mean": 30.0,
                "orchestration": {"subagents_spawned": 1, "max_depth": 1, "parallel_peak": 1, "tool_calls": 5, "retries": 0},
            },
        ]
        result = _compute_orchscores(tools, DEFAULT_WEIGHTS)
        assert result[0]["tool"] == "A"
        assert result[1]["tool"] == "B"
        assert result[0]["orch_score"] > result[1]["orch_score"]
        assert result[0]["rank"] == 1
        assert result[1]["rank"] == 2

    def test_single_tool(self):
        """Single tool always gets rank 1 and a score."""
        tools = [
            {"tool": "only", "success_rate": 0.75, "success_per_dollar": 5.0,
             "wall_clock_s_mean": 20.0, "orchestration": {}},
        ]
        result = _compute_orchscores(tools, DEFAULT_WEIGHTS)
        assert len(result) == 1
        assert result[0]["rank"] == 1
        assert 0 <= result[0]["orch_score"] <= 100

    def test_ties_get_same_orch_score(self):
        tools = [
            {"tool": "A", "success_rate": 0.5, "success_per_dollar": 10.0,
             "wall_clock_s_mean": 20.0, "orchestration": {"tool_calls": 5}},
            {"tool": "B", "success_rate": 0.5, "success_per_dollar": 10.0,
             "wall_clock_s_mean": 20.0, "orchestration": {"tool_calls": 5}},
        ]
        result = _compute_orchscores(tools, DEFAULT_WEIGHTS)
        assert result[0]["orch_score"] == result[1]["orch_score"]


# ── Pareto frontier ──────────────────────────────────────────────────

class TestPareto:
    def test_single_tool_is_frontier(self):
        tools = [
            {"tool": "A", "success_rate": 0.8, "cost_usd_total": 1.0},
        ]
        frontier = _compute_pareto(tools)
        assert frontier == {"A"}

    def test_dominated_excluded(self):
        """Tool B is dominated by A (lower success, higher cost).
        Tool C (0.7 success, $1.5 cost) is also dominated by A (0.9, $1.0)."""
        tools = [
            {"tool": "A", "success_rate": 0.9, "cost_usd_total": 1.0},
            {"tool": "B", "success_rate": 0.5, "cost_usd_total": 2.0},
            {"tool": "C", "success_rate": 0.7, "cost_usd_total": 1.5},
        ]
        frontier = _compute_pareto(tools)
        assert "A" in frontier       # best success, best cost
        assert "B" not in frontier   # dominated by A (worse at both)
        # C: success 0.7 < 0.9 (A), cost 1.5 > 1.0 (A) -> dominated by A
        assert "C" not in frontier

    def test_tie_not_dominated(self):
        """Equal in both dimensions -> neither dominates."""
        tools = [
            {"tool": "A", "success_rate": 0.8, "cost_usd_total": 1.0},
            {"tool": "B", "success_rate": 0.8, "cost_usd_total": 1.0},
        ]
        frontier = _compute_pareto(tools)
        assert "A" in frontier
        assert "B" in frontier

    def test_fallback_to_cost_usd_mean(self):
        """When cost_usd_total is None, fall back to cost_usd_mean."""
        tools = [
            {"tool": "A", "success_rate": 0.9, "cost_usd_total": None, "cost_usd_mean": 0.5},
            {"tool": "B", "success_rate": 0.6, "cost_usd_total": None, "cost_usd_mean": 1.0},
        ]
        frontier = _compute_pareto(tools)
        assert "A" in frontier
        assert "B" not in frontier


# ── matrix cells ─────────────────────────────────────────────────────

class TestMatrixCells:
    def test_basic_cell(self):
        records = [
            make_record("claude", "task1", 0, verifier_pass=True, judge_rationale="Great!"),
            make_record("claude", "task1", 1, verifier_pass=False, judge_rationale="Needs work"),
            make_record("claude", "task2", 0, verifier_pass=True),
        ]
        cells = _matrix_cells(records)
        assert len(cells) == 2  # 2 task-tool combos

        # Find task1
        task1 = [c for c in cells if c["task_id"] == "task1"][0]
        assert task1["tool"] == "claude"
        assert task1["trials"] == 2
        assert task1["success_rate"] == 0.5
        assert task1["sample_rationale"] == "Great!"

        task2 = [c for c in cells if c["task_id"] == "task2"][0]
        assert task2["trials"] == 1
        assert task2["success_rate"] == 1.0

    def test_multiple_tools(self):
        records = [
            make_record("A", "t1", 0, verifier_pass=True),
            make_record("A", "t2", 0, verifier_pass=False),
            make_record("B", "t1", 0, verifier_pass=True),
        ]
        cells = _matrix_cells(records)
        assert len(cells) == 3

    def test_failure_breakdown_in_cell(self):
        records = [
            make_record("tool", "t", 0, verifier_pass=True, failure_class="ok"),
            make_record("tool", "t", 1, verifier_pass=False, failure_class="timeout"),
            make_record("tool", "t", 2, verifier_pass=False, failure_class="crashed"),
        ]
        cells = _matrix_cells(records)
        assert len(cells) == 1
        assert cells[0]["failure_breakdown"] == {"ok": 1, "timeout": 1, "crashed": 1}


# ── integration: build() end-to-end ──────────────────────────────────

class TestBuildIntegration:
    def test_build_basic(self):
        """End-to-end: write records, run build(), verify outputs."""
        records = []
        tools = ["claude", "localllm"]
        tasks = ["codegen", "bugfix"]
        for tool in tools:
            for task in tasks:
                for trial in range(3):
                    passed = trial < 2  # 2/3 success per cell
                    records.append(make_record(
                        tool, task, trial,
                        verifier_pass=passed,
                        cost_usd=0.01 * (trial + 1),
                        wall_clock_s=5.0 + trial * 2.5,
                        ttfa_s=1.0,
                        subagents_spawned=1 if tool == "claude" else 0,
                    ))

        with tempfile.TemporaryDirectory() as tmp:
            write_records_to_dir(records, tmp)
            lb = build(tmp)

            # Verify leaderboard structure
            assert lb["schema_version"] == "1.0.0"
            assert lb["run_id"] == "test_run"
            assert "generated_at" in lb
            assert "weights" in lb
            assert "tools" in lb
            assert "tasks" in lb
            assert "matrix" in lb

            # Tools: 2 entries
            assert len(lb["tools"]) == 2
            ranks = [ts["rank"] for ts in lb["tools"]]
            assert sorted(ranks) == [1, 2]

            # Each tool has 6 trials (2 tasks x 3 trials each)
            for ts in lb["tools"]:
                assert ts["trials"] == 6
                # 4/6 successes (2 tasks each with 2/3)
                assert ts["success_rate"] == pytest.approx(4 / 6, rel=1e-3)

            # Tasks
            assert len(lb["tasks"]) == 2
            task_ids = sorted(t["task_id"] for t in lb["tasks"])
            assert task_ids == ["bugfix", "codegen"]

            # Matrix: 4 cells (2 tools x 2 tasks)
            assert len(lb["matrix"]) == 4

            # Verify leaderboard.json file exists
            lb_path = os.path.join(tmp, "leaderboard.json")
            assert os.path.exists(lb_path)
            with open(lb_path) as f:
                reloaded = json.load(f)
            assert reloaded["schema_version"] == "1.0.0"

            # Verify report.md exists
            md_path = os.path.join(tmp, "report.md")
            assert os.path.exists(md_path)
            with open(md_path, encoding="utf-8") as f:
                md_content = f.read()
            assert "orchcompare Leaderboard Report" in md_content
            assert "test_run" in md_content
            assert "claude" in md_content
            assert "localllm" in md_content

    def test_build_single_tool(self):
        records = [
            make_record("solo", "task1", 0),
            make_record("solo", "task1", 1),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            write_records_to_dir(records, tmp)
            lb = build(tmp)
            assert len(lb["tools"]) == 1
            assert lb["tools"][0]["tool"] == "solo"
            assert lb["tools"][0]["rank"] == 1

    def test_build_custom_weights(self):
        records = [
            make_record("A", "t1", 0, cost_usd=0.1),
            make_record("B", "t1", 0, cost_usd=0.2),
        ]
        custom_weights = {"success": 1.0, "cost_efficiency": 0, "latency": 0, "orchestration": 0}
        with tempfile.TemporaryDirectory() as tmp:
            write_records_to_dir(records, tmp)
            lb = build(tmp, weights=custom_weights)
            assert lb["weights"]["success"] == 1.0
            assert lb["weights"]["cost_efficiency"] == 0.0

    def test_build_empty_dir_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with pytest.raises(ValueError, match="No trial"):
                build(tmp)

    def test_pareto_in_output(self):
        """Verify that on_pareto_frontier appears in tool entries."""
        records = [
            make_record("alpha", "t1", 0, verifier_pass=True, cost_usd=0.01),
            make_record("beta", "t1", 0, verifier_pass=False, cost_usd=0.10),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            write_records_to_dir(records, tmp)
            lb = build(tmp)
            alpha = [t for t in lb["tools"] if t["tool"] == "alpha"][0]
            beta = [t for t in lb["tools"] if t["tool"] == "beta"][0]
            assert alpha["on_pareto_frontier"] is True
            # beta is dominated by alpha (lower success, higher cost)
            assert beta["on_pareto_frontier"] is False


# ── edge cases ───────────────────────────────────────────────────────

class TestEdgeCases:
    def test_all_trials_succeed(self):
        records = [make_record("perfect", "t", i, verifier_pass=True) for i in range(3)]
        with tempfile.TemporaryDirectory() as tmp:
            write_records_to_dir(records, tmp)
            lb = build(tmp)
            ts = lb["tools"][0]
            assert ts["success_rate"] == 1.0
            assert ts["failure_breakdown"] == {"ok": 3}

    def test_all_trials_fail(self):
        records = [
            make_record("failbot", "t", 0, verifier_pass=False, failure_class="crashed"),
            make_record("failbot", "t", 1, verifier_pass=False, failure_class="timeout"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            write_records_to_dir(records, tmp)
            lb = build(tmp)
            ts = lb["tools"][0]
            assert ts["success_rate"] == 0.0
            assert ts["failure_breakdown"] == {"crashed": 1, "timeout": 1}

    def test_missing_judge_scores(self):
        records = [
            make_record("tool", "t", 0, judge_correctness=None, judge_completeness=None, judge_quality=None),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            write_records_to_dir(records, tmp)
            lb = build(tmp)
            ts = lb["tools"][0]
            assert ts["judge_mean"] is None

    def test_different_tool_versions(self):
        records = [
            make_record("tool", "t", 0, tool_version="1.0"),
            make_record("tool", "t", 1, tool_version="2.0"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            write_records_to_dir(records, tmp)
            lb = build(tmp)
            ts = lb["tools"][0]
            # Picks first version encountered
            assert ts["tool_version"] in ("1.0", "2.0")
