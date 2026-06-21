"""Unit tests for the OpenHands adapter's PURE trajectory parsing.

These run collect_metrics on a canned trajectory fixture — OpenHands is NOT
invoked live (no Docker, no LLM key needed). The fixture mirrors the real
OpenHands trajectory schema (a JSON list of event_to_trajectory dicts with
`action`/`observation`, `llm_metrics.accumulated_cost`, and
`accumulated_token_usage`), confirmed against OpenHands tag 0.39.0.
"""
from __future__ import annotations

import os

import pytest

from adapters.base import RawRun
from adapters.openhands import OpenHandsAdapter

FIXTURE = os.path.join(
    os.path.dirname(__file__), "fixtures", "openhands", "trajectory.json"
)


def _raw() -> RawRun:
    return RawRun(
        workspace_dir=".",
        logs_dir=os.path.dirname(FIXTURE),
        log_files={"trajectory": FIXTURE},
        failure_class="ok",
    )


@pytest.fixture
def metrics():
    return OpenHandsAdapter().collect_metrics(_raw())


def test_fixture_exists():
    assert os.path.exists(FIXTURE), "trajectory fixture missing"


def test_tool_calls_count(metrics):
    # action events that are real tool calls: read, delegate, edit, run, finish.
    # the leading user "message" action is excluded.
    assert metrics.tool_calls == 5


def test_subagents_from_delegate(metrics):
    # exactly one AgentDelegateAction ("delegate") in the trajectory.
    assert metrics.subagents_spawned == 1


def test_tokens_from_accumulated_usage(metrics):
    # latest accumulated_token_usage (event id 9).
    assert metrics.tokens_in == 9100
    assert metrics.tokens_out == 1240
    assert metrics.tokens_cache == 6900


def test_cost_from_accumulated_cost(metrics):
    # cost taken straight from OpenHands' own accumulated_cost (max across events).
    assert metrics.cost_usd == pytest.approx(0.048750, abs=1e-6)


def test_model_reported(metrics):
    assert metrics.model_reported == "claude-sonnet-4-6"


def test_time_to_first_action(metrics):
    # first event @ 10:00:00.000, first ACTION (the read) @ 10:00:01.500.
    assert metrics.time_to_first_action_s == pytest.approx(1.5, abs=1e-3)


def test_extra_event_count(metrics):
    assert metrics.extra.get("openhands_event_count") == 10


def test_missing_trajectory_is_safe():
    raw = RawRun(
        workspace_dir=".",
        logs_dir=".",
        log_files={"trajectory": "does_not_exist.json"},
    )
    m = OpenHandsAdapter().collect_metrics(raw)
    # PURE + defensive: no exception, all cost/token fields stay None.
    assert m.tool_calls is None
    assert m.cost_usd is None
    assert m.tokens_in is None


def test_run_without_install_classifies_error(tmp_path, monkeypatch):
    """If OpenHands isn't installed, run() must classify, not raise."""
    import importlib.util

    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    monkeypatch.setattr("shutil.which", lambda name: None)

    from adapters.base import TaskSpec

    adapter = OpenHandsAdapter()
    task = TaskSpec(task_id="t1", prompt="do a thing")
    raw = adapter.run(
        task,
        workspace_dir=str(tmp_path),
        logs_dir=str(tmp_path / "logs"),
        timeout_s=5,
    )
    assert raw.failure_class == "error"
    assert raw.exit_ok is False
    assert "not installed" in raw.error_text.lower()
    assert raw.log_files["trajectory"].endswith("openhands_trajectory.json")
