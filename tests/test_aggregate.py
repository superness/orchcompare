"""Lane L-F tests — synthesize RunRecords, build a leaderboard, assert shape."""
from __future__ import annotations

import json
import os

import pytest

from core.schema import RunRecord, Metrics, JudgeScores
from report import aggregate


def _make_record(run_dir, tool, task, trial, *, passed, cost, judge,
                 wall, subagents=None, tool_calls=None, model="claude-sonnet-4-6",
                 failure_class="ok", rationale="looks fine"):
    rec = RunRecord(
        tool=tool,
        task_id=task,
        trial=trial,
        tool_version="1.0",
        run_id=os.path.basename(run_dir),
        verifier_pass=passed,
        failure_class=failure_class if not passed else "ok",
        judge=JudgeScores(correctness=judge, completeness=judge, quality=judge,
                          rationale=rationale, judge_model="claude-sonnet-4-6"),
        metrics=Metrics(
            cost_usd=cost,
            wall_clock_s=wall,
            time_to_first_action_s=(wall / 4 if wall else None),
            subagents_spawned=subagents,
            tool_calls=tool_calls,
            model_reported=model,
        ),
    )
    cell = os.path.join(run_dir, tool, task)
    os.makedirs(cell, exist_ok=True)
    rec.save(os.path.join(cell, f"trial{trial}.json"))
    return rec


@pytest.fixture()
def run_dir(tmp_path):
    """Two tools x two tasks x two trials, varied pass/cost/judge."""
    rd = os.path.join(str(tmp_path), "run-test-001")
    os.makedirs(rd, exist_ok=True)

    # toolA: expensive, high success
    # task t1: pass, pass  (success 1.0)
    _make_record(rd, "toolA", "t1", 0, passed=True, cost=0.10, judge=5.0,
                 wall=20.0, subagents=3, tool_calls=12)
    _make_record(rd, "toolA", "t1", 1, passed=True, cost=0.12, judge=4.0,
                 wall=22.0, subagents=2, tool_calls=10)
    # task t2: pass, fail  (success 0.5)
    _make_record(rd, "toolA", "t2", 0, passed=True, cost=0.20, judge=4.0,
                 wall=30.0, subagents=4, tool_calls=20)
    _make_record(rd, "toolA", "t2", 1, passed=False, cost=0.18, judge=2.0,
                 wall=28.0, subagents=1, tool_calls=8, failure_class="wrong_output")

    # toolB: cheap, lower success
    # task t1: pass, fail  (success 0.5)
    _make_record(rd, "toolB", "t1", 0, passed=True, cost=0.01, judge=3.0,
                 wall=8.0, subagents=0, tool_calls=3, model="deepseek-chat")
    _make_record(rd, "toolB", "t1", 1, passed=False, cost=0.01, judge=2.0,
                 wall=9.0, subagents=0, tool_calls=2, model="deepseek-chat",
                 failure_class="crashed")
    # task t2: fail, fail  (success 0.0)
    _make_record(rd, "toolB", "t2", 0, passed=False, cost=0.02, judge=1.0,
                 wall=10.0, subagents=0, tool_calls=4, model="deepseek-chat",
                 failure_class="timeout")
    _make_record(rd, "toolB", "t2", 1, passed=False, cost=0.02, judge=1.0,
                 wall=11.0, subagents=0, tool_calls=5, model="deepseek-chat",
                 failure_class="timeout")
    return rd


def test_top_level_keys(run_dir):
    lb = aggregate.build(run_dir)
    for k in ("schema_version", "generated_at", "run_id", "tools", "tasks", "matrix"):
        assert k in lb, f"missing top-level key {k}"
    assert lb["schema_version"] == "1.0.0"
    assert lb["run_id"] == "run-test-001"
    assert isinstance(lb["weights"], dict)
    assert abs(sum(lb["weights"].values()) - 1.0) < 1e-6


def test_tools_sorted_and_ranked(run_dir):
    lb = aggregate.build(run_dir)
    tools = lb["tools"]
    assert len(tools) == 2
    scores = [t["orch_score"] for t in tools]
    assert scores == sorted(scores, reverse=True), "tools not sorted by orch_score desc"
    assert [t["rank"] for t in tools] == [1, 2]
    for t in tools:
        assert 0.0 <= t["orch_score"] <= 100.0


def test_success_rate_correct(run_dir):
    lb = aggregate.build(run_dir)
    by = {t["tool"]: t for t in lb["tools"]}
    # toolA: 3 of 4 trials pass
    assert by["toolA"]["success_rate"] == pytest.approx(0.75)
    assert by["toolA"]["trials"] == 4
    # toolB: 1 of 4 trials pass
    assert by["toolB"]["success_rate"] == pytest.approx(0.25)


def test_cost_math(run_dir):
    lb = aggregate.build(run_dir)
    by = {t["tool"]: t for t in lb["tools"]}
    a = by["toolA"]
    total = 0.10 + 0.12 + 0.20 + 0.18
    n_success = 3
    assert a["cost_usd_total"] == pytest.approx(total)
    assert a["success_per_dollar"] == pytest.approx(n_success / total)
    assert a["cost_per_success"] == pytest.approx(total / n_success)
    # toolB: cost_per_success = total / 1 success
    b = by["toolB"]
    btotal = 0.01 + 0.01 + 0.02 + 0.02
    assert b["cost_per_success"] == pytest.approx(btotal / 1)


def test_pareto_frontier(run_dir):
    lb = aggregate.build(run_dir)
    on = [t["tool"] for t in lb["tools"] if t["on_pareto_frontier"]]
    assert on, "expected at least one tool on the pareto frontier"
    # toolB is cheapest; toolA is most successful — both should be non-dominated.
    assert "toolB" in on


def test_matrix_populated(run_dir):
    lb = aggregate.build(run_dir)
    matrix = lb["matrix"]
    # 2 tools x 2 tasks = 4 cells
    assert len(matrix) == 4
    cell = next(c for c in matrix if c["tool"] == "toolA" and c["task_id"] == "t1")
    assert cell["success_rate"] == pytest.approx(1.0)
    assert cell["trials"] == 2
    assert cell["judge_mean"] is not None
    # a failing cell should carry a failure_breakdown entry
    bt2 = next(c for c in matrix if c["tool"] == "toolB" and c["task_id"] == "t2")
    assert bt2["failure_breakdown"].get("timeout") == 2
    assert isinstance(bt2["sample_rationale"], str)


def test_tasks_catalogue(run_dir):
    lb = aggregate.build(run_dir)
    ids = {t["task_id"] for t in lb["tasks"]}
    assert ids == {"t1", "t2"}
    for t in lb["tasks"]:
        assert "category" in t


def test_stdev_present(run_dir):
    lb = aggregate.build(run_dir)
    for t in lb["tools"]:
        assert "success_rate_stdev" in t
        assert t["success_rate_stdev"] >= 0.0


def test_weights_override(run_dir):
    lb = aggregate.build(run_dir, weights={"success": 1.0, "cost_efficiency": 1.0,
                                           "latency": 1.0, "orchestration": 1.0})
    # all-equal weights renormalize to 0.25 each
    for v in lb["weights"].values():
        assert v == pytest.approx(0.25)


def test_write_outputs(run_dir, tmp_path, monkeypatch):
    # write() writes to repo root + run_dir; verify run_dir artifacts exist.
    lb = aggregate.write(run_dir)
    assert os.path.isfile(os.path.join(run_dir, "leaderboard.json"))
    assert os.path.isfile(os.path.join(run_dir, "report.md"))
    with open(os.path.join(run_dir, "leaderboard.json"), encoding="utf-8") as fh:
        loaded = json.load(fh)
    assert loaded["run_id"] == lb["run_id"]


def test_schema_validation(run_dir):
    jsonschema = pytest.importorskip("jsonschema")
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    schema_path = os.path.join(repo_root, "docs", "leaderboard.schema.json")
    with open(schema_path, encoding="utf-8") as fh:
        schema = json.load(fh)
    lb = aggregate.build(run_dir)
    jsonschema.validate(instance=lb, schema=schema)
