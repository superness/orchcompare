"""Unit test for the Claude adapter's PURE metric parsing (no live CLI)."""
import os

from adapters.base import RawRun
from adapters.claude_superpowers import ClaudeSuperpowersAdapter
from core.pricing import cost_usd

FIXTURE = os.path.join(
    os.path.dirname(__file__), "fixtures", "claude", "session.jsonl"
)


def _raw():
    return RawRun(
        workspace_dir="/tmp/ws",
        logs_dir="/tmp/logs",
        log_files={"session_jsonl": FIXTURE},
    )


def test_collect_metrics_parses_fixture():
    adapter = ClaudeSuperpowersAdapter()
    assert adapter.name == "claude"

    m = adapter.collect_metrics(_raw())

    # Token sums across all assistant usage objects.
    assert m.tokens_in == 1850 + 640 + 410 + 380          # 3280
    assert m.tokens_out == 220 + 95 + 60 + 140            # 515
    # cache_read + cache_creation summed together.
    assert m.tokens_cache == (12000 + 3000) + 15200 + 16100 + 16800  # 63100

    # tool_use blocks: Task + Write + Bash.
    assert m.tool_calls == 3
    # One Task tool_use == one subagent.
    assert m.subagents_spawned == 1
    # Subagents present but no explicit depth field -> approximated to 1.
    assert m.max_depth == 1

    assert m.model_reported == "claude-sonnet-4-6"

    # cost is computed and matches core.pricing for the parsed model.
    assert m.cost_usd is not None
    assert m.cost_usd == cost_usd(
        "claude-sonnet-4-6", m.tokens_in, m.tokens_out, m.tokens_cache
    )
    assert m.cost_usd > 0


def test_missing_session_returns_empty_metrics():
    adapter = ClaudeSuperpowersAdapter()
    raw = RawRun(workspace_dir="/tmp/ws", logs_dir="/tmp/logs", log_files={})
    m = adapter.collect_metrics(raw)
    assert m.tokens_in is None
    assert m.cost_usd is None
    # No transcript -> default Metrics(): every field None (not applicable).
    assert m.subagents_spawned is None
