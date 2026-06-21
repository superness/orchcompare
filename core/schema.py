"""Unified data contract for orchcompare.

Every adapter parses its tool's native logs into `Metrics`. The runner wraps
that with scoring + identity into a `RunRecord` (one per tool x task x trial),
serialized to `results/<run_id>/<cell>.json`. The aggregator reads RunRecords
and emits `leaderboard.json` (shape frozen in docs/leaderboard.schema.json).

This module is the FROZEN contract. Lanes build against it. Add fields only by
appending optional ones with defaults so existing records stay loadable.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict, fields
from typing import Any, Optional

SCHEMA_VERSION = "1.0.0"

# Closed vocabulary for how a run ended. Adapters/runner classify into one.
FAILURE_CLASSES = ("ok", "timeout", "wrong_output", "crashed", "refused", "error")


def _coerce(cls, data: dict) -> Any:
    """Build a dataclass from a dict, ignoring unknown keys (forward-compat)."""
    known = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in data.items() if k in known})


@dataclass
class VerifierCheck:
    """One named hard check from a task's verify.py."""
    name: str
    passed: bool
    detail: str = ""


@dataclass
class JudgeScores:
    """LLM-as-judge rubric scores (1-5). Null until the judge runs."""
    correctness: Optional[float] = None
    completeness: Optional[float] = None
    quality: Optional[float] = None
    rationale: str = ""
    judge_model: str = ""

    @property
    def mean(self) -> Optional[float]:
        vals = [v for v in (self.correctness, self.completeness, self.quality) if v is not None]
        return sum(vals) / len(vals) if vals else None


@dataclass
class Metrics:
    """Unified metrics parsed by an adapter from one tool run.

    A tool that has no concept of a field reports None (NOT 0) so the
    aggregator can distinguish "zero" from "not applicable".
    """
    # cost
    tokens_in: Optional[int] = None
    tokens_out: Optional[int] = None
    tokens_cache: Optional[int] = None
    cost_usd: Optional[float] = None
    model_reported: str = ""
    # latency (seconds)
    wall_clock_s: Optional[float] = None
    time_to_first_action_s: Optional[float] = None
    # orchestration behavior
    subagents_spawned: Optional[int] = None
    max_depth: Optional[int] = None
    parallel_peak: Optional[int] = None
    tool_calls: Optional[int] = None
    retries: Optional[int] = None
    # free-form, tool-specific extras for debugging / drill-down
    extra: dict = field(default_factory=dict)


@dataclass
class RunRecord:
    """One cell of the benchmark matrix: a single tool x task x trial run."""
    # identity
    tool: str
    task_id: str
    trial: int = 0
    tool_version: str = ""
    started_at: str = ""        # ISO8601
    ended_at: str = ""          # ISO8601
    run_id: str = ""            # the parent benchmark run id
    # outcome
    verifier_pass: Optional[bool] = None
    verifier_checks: list[VerifierCheck] = field(default_factory=list)
    judge: JudgeScores = field(default_factory=JudgeScores)
    failure_class: str = "ok"   # one of FAILURE_CLASSES
    error_text: str = ""
    # measured metrics
    metrics: Metrics = field(default_factory=Metrics)
    # reproducibility
    input_hash: str = ""        # hash of (prompt + seed workspace)
    config_snapshot: dict = field(default_factory=dict)
    artifacts_dir: str = ""     # where the finished sandbox lives

    # ---- serialization ------------------------------------------------
    def to_dict(self) -> dict:
        return asdict(self)

    def to_json(self, **kw) -> str:
        return json.dumps(self.to_dict(), indent=2, **kw)

    @classmethod
    def from_dict(cls, data: dict) -> "RunRecord":
        d = dict(data)
        d["verifier_checks"] = [_coerce(VerifierCheck, c) for c in d.get("verifier_checks", [])]
        d["judge"] = _coerce(JudgeScores, d.get("judge", {}) or {})
        d["metrics"] = _coerce(Metrics, d.get("metrics", {}) or {})
        return _coerce(cls, d)

    @classmethod
    def load(cls, path: str) -> "RunRecord":
        with open(path, "r", encoding="utf-8") as fh:
            return cls.from_dict(json.load(fh))

    def save(self, path: str) -> None:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(self.to_json())
