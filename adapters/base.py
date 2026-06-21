"""Adapter contract. One concrete adapter per orchestration tool.

An adapter knows how to (1) invoke its tool headless against a seeded
workspace, and (2) parse that tool's native logs into the unified `Metrics`.
The runner owns sandboxing, timing, scoring, and RunRecord assembly — adapters
stay focused on "drive the tool" + "read its logs".

Splitting run() from collect_metrics() means parsing is unit-testable against a
canned log fixture with no live tool. Every adapter ships a fixture + test.
"""
from __future__ import annotations

import abc
from dataclasses import dataclass, field
from typing import Any, Optional

from core.schema import Metrics


@dataclass
class TaskSpec:
    """The portion of a task an adapter needs to run it."""
    task_id: str
    prompt: str
    timeout_s: int = 480
    category: str = ""
    workspace_src: Optional[str] = None
    raw: dict = field(default_factory=dict)   # full task.yaml for adapters that need more


@dataclass
class RawRun:
    """Result of invoking a tool: where it ran + where its logs landed.

    `started_at`/`ended_at` are ISO8601 wall-clock stamps set by the adapter
    around the actual tool invocation (the runner also times the whole cell).
    """
    workspace_dir: str
    logs_dir: str
    exit_ok: bool = True
    failure_class: str = "ok"     # see core.schema.FAILURE_CLASSES
    error_text: str = ""
    started_at: str = ""
    ended_at: str = ""
    log_files: dict = field(default_factory=dict)   # logical name -> path
    extra: dict = field(default_factory=dict)


class OrchestratorAdapter(abc.ABC):
    """Subclass per tool. `name` must be stable (used as the tool key)."""

    name: str = "abstract"

    @property
    @abc.abstractmethod
    def version(self) -> str:
        """Tool version string, best-effort (e.g. `claude --version`)."""

    @abc.abstractmethod
    def run(self, task: TaskSpec, workspace_dir: str, logs_dir: str,
            timeout_s: int) -> RawRun:
        """Invoke the tool headless against workspace_dir. Must not raise for
        ordinary tool failures — classify into RawRun.failure_class instead.
        Reserve exceptions for harness bugs."""

    @abc.abstractmethod
    def collect_metrics(self, raw: RawRun) -> Metrics:
        """Parse the tool's logs (raw.log_files / raw.logs_dir) into Metrics.
        Pure: no network, no tool invocation. Unit-tested on fixtures."""

    # optional hook: adapters may override to check the tool/service is up
    def healthcheck(self) -> tuple[bool, str]:
        return True, ""
