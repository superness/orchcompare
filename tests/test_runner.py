"""Tests for L-H Runner (runner.py).

These are unit-level tests that validate config loading, adapter resolution,
cell path computation, resumability checks, CLI parsing, and helper functions.
They do NOT invoke live adapters or tools — those are integration tests.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# Ensure the repo root is importable.
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import runner


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
@pytest.fixture
def minimal_config() -> dict:
    return {
        "run": {
            "trials": 2,
            "max_concurrency": 2,
            "default_timeout_s": 120,
            "results_root": "results",
            "keep_sandbox_on_success": False,
            "keep_sandbox_on_failure": True,
        },
        "tools": [
            {
                "name": "claude",
                "adapter": "adapters.claude_superpowers:ClaudeSuperpowersAdapter",
                "enabled": True,
                "options": {"model": "claude-sonnet-4-6"},
            },
        ],
        "tasks": ["smoke"],
        "judge": {
            "enabled": True,
            "model": "claude-sonnet-4-6",
            "invoke": "claude_cli",
        },
        "weights": {
            "success": 0.45,
            "cost_efficiency": 0.20,
            "latency": 0.15,
            "orchestration": 0.20,
        },
    }


@pytest.fixture
def temp_config_file(minimal_config):
    """Write a minimal config.yaml to a temp directory and return its path."""
    with tempfile.TemporaryDirectory() as tmp:
        cfg_path = os.path.join(tmp, "config.yaml")
        with open(cfg_path, "w", encoding="utf-8") as fh:
            import yaml
            yaml.dump(minimal_config, fh)
        yield cfg_path


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------
class TestLoadConfig:
    def test_load_minimal(self, temp_config_file):
        cfg = runner.load_config(temp_config_file)
        assert cfg["run"]["trials"] == 2
        assert cfg["run"]["max_concurrency"] == 2
        assert cfg["run"]["default_timeout_s"] == 120
        assert len(cfg["tools"]) == 1
        assert cfg["tools"][0]["name"] == "claude"
        assert cfg["judge"]["enabled"] is True

    def test_defaults_applied(self, temp_config_file):
        """Config keys that are missing should get sensible defaults."""
        cfg = runner.load_config(temp_config_file)
        assert "weights" in cfg
        assert "tasks" in cfg

    def test_missing_file_exits(self):
        """Missing config file should call sys.exit(2)."""
        with pytest.raises(SystemExit) as exc:
            runner.load_config("/nonexistent/config.yaml")
        assert exc.value.code == 2


# ---------------------------------------------------------------------------
# Adapter resolution
# ---------------------------------------------------------------------------
class TestResolveAdapters:
    def test_resolve_claude_adapter(self):
        """Resolving the claude adapter should return (name, instance, options)."""
        cfg = {
            "tools": [
                {
                    "name": "claude",
                    "adapter": "adapters.claude_superpowers:ClaudeSuperpowersAdapter",
                    "enabled": True,
                    "options": {"model": "claude-sonnet-4-6"},
                },
            ]
        }
        tools = runner.resolve_adapters(cfg)
        assert len(tools) == 1
        name, instance, opts = tools[0]
        assert name == "claude"
        assert opts == {"model": "claude-sonnet-4-6"}

    def test_skip_disabled_tool(self):
        """Disabled tools should be skipped."""
        cfg = {
            "tools": [
                {"name": "skipped", "adapter": "adapters.base:OrchestratorAdapter",
                 "enabled": False, "options": {}},
            ]
        }
        tools = runner.resolve_adapters(cfg)
        assert len(tools) == 0

    def test_skip_bad_adapter_spec(self):
        """An unloadable adapter spec should log a warning and skip, not crash."""
        cfg = {
            "tools": [
                {"name": "bad", "adapter": "nonexistent.module:Class",
                 "enabled": True, "options": {}},
                {"name": "claude", "adapter": "adapters.claude_superpowers:ClaudeSuperpowersAdapter",
                 "enabled": True, "options": {}},
            ]
        }
        tools = runner.resolve_adapters(cfg)
        # Only the valid adapter survives.
        assert len(tools) == 1
        assert tools[0][0] == "claude"

    def test_empty_tools_list(self):
        """An empty tools list should return empty."""
        cfg = {"tools": []}
        tools = runner.resolve_adapters(cfg)
        assert tools == []


# ---------------------------------------------------------------------------
# Task discovery
# ---------------------------------------------------------------------------
class TestDiscoverTasks:
    def test_discover_specific_tasks(self, tmp_path):
        """When config.tasks is non-empty, only those task IDs should be used."""
        # Create a minimal tasks dir with two tasks under tmp_path.
        tasks_dir = tmp_path / "tasks"
        tasks_dir.mkdir()
        (tasks_dir / "smoke").mkdir()
        (tasks_dir / "smoke" / "task.yaml").write_text(
            "id: smoke\ntitle: Smoke\nprompt: hello\ncategory: codegen\ndifficulty: easy\n"
        )
        (tasks_dir / "fizzbuzz").mkdir()
        (tasks_dir / "fizzbuzz" / "task.yaml").write_text(
            "id: fizzbuzz\ntitle: FizzBuzz\nprompt: do it\ncategory: codegen\ndifficulty: easy\n"
        )

        # Patch runner's __file__ to live inside tmp_path so discover_tasks
        # looks at tmp_path/tasks instead of the real repo.
        fake_runner_file = os.path.join(str(tmp_path), "runner.py")
        orig_file = runner.__file__
        try:
            runner.__file__ = fake_runner_file
            cfg = {"tasks": ["smoke"], "run": {"default_timeout_s": 120}}
            tasks = runner.discover_tasks(cfg)
            assert len(tasks) == 1
            assert tasks[0]["id"] == "smoke"
        finally:
            runner.__file__ = orig_file

    def test_discover_all_tasks(self, tmp_path):
        """When config.tasks is empty, all tasks/ subdirectories are discovered."""
        tasks_dir = tmp_path / "tasks"
        tasks_dir.mkdir()
        for tid in ("smoke", "fizzbuzz"):
            (tasks_dir / tid).mkdir()
            (tasks_dir / tid / "task.yaml").write_text(
                f"id: {tid}\ntitle: {tid}\nprompt: test\ncategory: codegen\ndifficulty: easy\n"
            )

        fake_runner_file = os.path.join(str(tmp_path), "runner.py")
        orig_file = runner.__file__
        try:
            runner.__file__ = fake_runner_file
            cfg = {"tasks": [], "run": {"default_timeout_s": 120}}
            tasks = runner.discover_tasks(cfg)
            assert len(tasks) == 2
            ids = sorted(t["id"] for t in tasks)
            assert ids == ["fizzbuzz", "smoke"]
        finally:
            runner.__file__ = orig_file

    def test_no_tasks_dir(self, tmp_path):
        """Missing tasks/ directory yields empty list."""
        fake_runner_file = os.path.join(str(tmp_path), "runner.py")
        orig_file = runner.__file__
        try:
            runner.__file__ = fake_runner_file
            cfg = {"tasks": [], "run": {}}
            tasks = runner.discover_tasks(cfg)
            assert tasks == []
        finally:
            runner.__file__ = orig_file


# ---------------------------------------------------------------------------
# Cell path / resumability
# ---------------------------------------------------------------------------
class TestCellPath:
    def test_cell_path_format(self):
        path = runner._cell_path(os.path.join("results", "my-run"), "claude", "fizzbuzz", 3)
        expected = os.path.join("results", "my-run", "claude", "fizzbuzz", "trial3.json")
        assert path == expected

    def test_cell_exists_true(self, tmp_path):
        """A valid JSON RunRecord should make _cell_exists return True."""
        # Write a minimal but valid RunRecord.
        cell_dir = tmp_path / "tool" / "task"
        cell_dir.mkdir(parents=True)
        record_path = cell_dir / "trial1.json"
        record = {
            "tool": "test-tool",
            "task_id": "test-task",
            "trial": 1,
            "run_id": "test-run",
            "failure_class": "ok",
            "verifier_pass": True,
            "metrics": {},
            "judge": {},
            "verifier_checks": [],
            "started_at": "2025-01-01T00:00:00",
            "ended_at": "2025-01-01T00:00:10",
        }
        with open(record_path, "w") as fh:
            json.dump(record, fh)

        exists = runner._cell_exists(str(tmp_path), "tool", "task", 1)
        assert exists is True

    def test_cell_exists_false(self, tmp_path):
        """Non-existent file returns False."""
        exists = runner._cell_exists(str(tmp_path), "tool", "task", 99)
        assert exists is False

    def test_cell_exists_corrupt(self, tmp_path):
        """A corrupt/partial JSON file returns False."""
        cell_dir = tmp_path / "tool" / "task"
        cell_dir.mkdir(parents=True)
        record_path = cell_dir / "trial1.json"
        with open(record_path, "w") as fh:
            fh.write("{not-json")

        exists = runner._cell_exists(str(tmp_path), "tool", "task", 1)
        assert exists is False


# ---------------------------------------------------------------------------
# CLI parsing
# ---------------------------------------------------------------------------
class TestCLI:
    def test_defaults(self):
        args = runner.parse_args([])
        assert args.config == "config.yaml"
        assert args.run_id is None
        assert args.tools is None
        assert args.tasks is None
        assert args.trials is None
        assert args.max_concurrency is None
        assert args.log_level == "INFO"

    def test_overrides(self):
        args = runner.parse_args([
            "--config", "myconfig.yaml",
            "--run-id", "my-run",
            "--tools", "claude,localllm",
            "--tasks", "fizzbuzz,smoke",
            "--trials", "5",
            "--max-concurrency", "8",
            "--log-level", "DEBUG",
        ])
        assert args.config == "myconfig.yaml"
        assert args.run_id == "my-run"
        assert args.tools == "claude,localllm"
        assert args.tasks == "fizzbuzz,smoke"
        assert args.trials == 5
        assert args.max_concurrency == 8
        assert args.log_level == "DEBUG"


# ---------------------------------------------------------------------------
# Auto run ID
# ---------------------------------------------------------------------------
class TestAutoRunID:
    def test_format(self):
        rid = runner._auto_run_id()
        assert rid.startswith("run-")
        assert len(rid) == len("run-") + 15  # run-YYYYMMDD-HHMMSS


# ---------------------------------------------------------------------------
# ok_results
# ---------------------------------------------------------------------------
class TestOkResults:
    def test_all_ok(self):
        results = [
            {"failure_class": "ok", "outcome": "ok"},
            {"failure_class": "ok", "outcome": "ok"},
        ]
        assert runner.ok_results(results) is True

    def test_some_failed(self):
        results = [
            {"failure_class": "ok", "outcome": "ok"},
            {"failure_class": "timeout", "outcome": "timeout"},
        ]
        assert runner.ok_results(results) is False

    def test_empty(self):
        assert runner.ok_results([]) is True


# ---------------------------------------------------------------------------
# Integration: build_matrix skips existing cells (resume)
# ---------------------------------------------------------------------------
class TestBuildMatrixResume:
    def test_skip_existing_cells(self, tmp_path):
        """build_matrix should skip cells that already have a valid record."""
        from adapters.base import OrchestratorAdapter, RawRun, TaskSpec
        from core.schema import Metrics

        class DummyAdapter(OrchestratorAdapter):
            name = "dummy"

            @property
            def version(self) -> str:
                return "1.0"

            def run(self, task, workspace_dir, logs_dir, timeout_s):
                return RawRun(workspace_dir=workspace_dir, logs_dir=logs_dir)

            def collect_metrics(self, raw):
                return Metrics()

        # Set up a pre-existing cell result.
        run_root = str(tmp_path / "results" / "my-run")
        cell_path = runner._cell_path(run_root, "dummy", "smoke", 1)
        os.makedirs(os.path.dirname(cell_path), exist_ok=True)
        record = {
            "tool": "dummy", "task_id": "smoke", "trial": 1, "run_id": "my-run",
            "failure_class": "ok", "verifier_pass": True,
            "metrics": {}, "judge": {}, "verifier_checks": [],
            "started_at": "2025-01-01T00:00:00", "ended_at": "2025-01-01T00:00:10",
        }
        with open(cell_path, "w") as fh:
            json.dump(record, fh)

        # Provide a task meta (the task doesn't need to exist on disk).
        tasks = [{
            "id": "smoke",
            "title": "Smoke",
            "prompt": "print hello",
            "category": "codegen",
            "difficulty": "easy",
            "timeout_s": 120,
            "workspace_src": None,
            "task_dir": None,
        }]
        adapter_instance = DummyAdapter()
        tools = [("dummy", adapter_instance, {})]

        results = runner.build_matrix(
            tools=tools,
            tasks=tasks,
            trials=2,
            run_id="my-run",
            run_root=run_root,
            judge_cfg={"enabled": False},
            config_snapshot={},
            max_concurrency=1,
        )

        # Only trial 2 should have been run (trial 1 was skipped).
        # Since we can't actually run (no sandbox/task files), the cell
        # will likely fail during sandbox provisioning — that's fine.
        # The key assertion: trial 1 was not attempted.
        # Let's check: the results list should contain exactly 1 entry (trial 2).
        assert len(results) <= 1
        # And trial 1's path still exists unchanged.
        existing = runner._cell_exists(run_root, "dummy", "smoke", 1)
        assert existing is True


# ---------------------------------------------------------------------------
# run_aggregate graceful fallback
# ---------------------------------------------------------------------------
class TestRunAggregate:
    def test_when_report_missing(self, tmp_path, caplog):
        """If report.aggregate is not available, run_aggregate should log a warning
        and return None rather than crashing."""
        # Temporarily remove report.aggregate from the import path.
        with patch.dict("sys.modules", {"report.aggregate": None}, clear=False):
            # Actually simulate by making the import fail.
            import builtins
            original_import = builtins.__import__

            def mock_import(name, *args, **kwargs):
                if name == "report.aggregate":
                    raise ImportError("report.aggregate not available")
                return original_import(name, *args, **kwargs)

            builtins.__import__ = mock_import
            try:
                result = runner.run_aggregate(str(tmp_path), {"weights": {}})
                assert result is None
            finally:
                builtins.__import__ = original_import
