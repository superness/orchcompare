"""L-B unit test: LocalLLMAbuddiAdapter.collect_metrics on a canned SSE log.

PURE parse only — never touches the live :8000 service.
"""
from __future__ import annotations

import os

from adapters.base import RawRun
from adapters.localllm_abuddi import LocalLLMAbuddiAdapter

FIXTURE = os.path.join(
    os.path.dirname(__file__), "fixtures", "localllm", "events.jsonl"
)


def _metrics():
    adapter = LocalLLMAbuddiAdapter(model="deepseek-reasoner")
    raw = RawRun(workspace_dir=".", logs_dir=".")
    raw.log_files["events"] = FIXTURE
    return adapter.collect_metrics(raw)


def test_fixture_exists():
    assert os.path.exists(FIXTURE), FIXTURE


def test_subagents_spawned():
    # three unique spawned sessions: child-aaa, child-bbb, child-ccc
    assert _metrics().subagents_spawned == 3


def test_parallel_peak():
    # aaa, bbb, ccc all active before any done -> peak 3
    assert _metrics().parallel_peak == 3


def test_max_depth():
    # child-ccc spawned at depth 1
    assert _metrics().max_depth == 1


def test_tool_calls():
    # two tool_call events: write_file, run_tests
    assert _metrics().tool_calls == 2


def test_tokens_parsed_from_done_usage():
    m = _metrics()
    assert m.tokens_in == 1820
    assert m.tokens_out == 640
    assert m.tokens_cache == 256


def test_model_and_cost():
    m = _metrics()
    assert m.model_reported == "deepseek-reasoner"
    # cost computed via core.pricing for deepseek-reasoner; must be positive.
    assert m.cost_usd is not None and m.cost_usd > 0


def test_time_to_first_action():
    m = _metrics()
    # first event _recv_at=1000.0 (token, also an action) -> ttfa == 0.0
    assert m.time_to_first_action_s == 0.0


def test_empty_log_returns_blank_metrics():
    adapter = LocalLLMAbuddiAdapter()
    raw = RawRun(workspace_dir=".", logs_dir=".")
    raw.log_files["events"] = os.path.join(
        os.path.dirname(__file__), "fixtures", "localllm", "__nonexistent__.jsonl"
    )
    m = adapter.collect_metrics(raw)
    assert m.subagents_spawned is None
    assert m.tool_calls is None
    assert m.tokens_in is None
