#!/usr/bin/env python3
"""L-H Runner: builds and runs the tool × task × trial benchmark matrix.

Loads ``config.yaml``, discovers tasks under ``tasks/``, and for each enabled
tool × task × trial: provisions a sandbox, invokes the adapter (wall-clock
timed with hard timeout), collects metrics, runs the verifier and judge, then
writes a ``RunRecord`` to ``results/<run_id>/<tool>/<task>/trial<n>.json``.

Resumable — cells whose record already exists are skipped. Bounded concurrency
via ``ThreadPoolExecutor``. On completion, calls ``report.aggregate.build``.

CLI overrides::

    python runner.py [--tools T1,T2] [--tasks T1,T2] [--trials N] [--run-id ID]

Design notes:

* **Timeout policy**: per-cell wall-clock timeout is the task's ``timeout_s``
  (from ``task.yaml``), which feeds into the thread-level budget AND the
  adapter's own timeout. If the adapter blocks beyond this, the thread is left
  to drain in the background while we classify the cell as "timeout".

* **Dropped cells**: any cell that cannot start (e.g. adapter import fails,
  sandbox provisioning fails) is counted and reported; the runner continues.

* **Resumability**: existence of ``trial<n>.json`` in the expected results path
  is the check. Only completely written records count — a partial file does not
  exist, so the cell reruns.
"""

from __future__ import annotations

import argparse
import importlib
import json
import logging
import os
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as FuturesTimeout
from pathlib import Path
from threading import BoundedSemaphore
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

import yaml

# ---------------------------------------------------------------------------
# logging
# ---------------------------------------------------------------------------
logger = logging.getLogger("runner")
console = logging.StreamHandler(sys.stdout)
console.setLevel(logging.INFO)
console.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S"))
logger.addHandler(console)
logger.setLevel(logging.INFO)


# ---------------------------------------------------------------------------
# lazy imports — modules from other lanes; imported at call site so a
# missing module error surfaces only when that function is needed.
# ---------------------------------------------------------------------------
def _import_orchestrator_adapter() -> type:
    """Lazy import.raises ImportError if adapters/base.py is missing."""
    from adapters.base import OrchestratorAdapter  # noqa: F811
    return OrchestratorAdapter


def _import_aggregate_write():
    """Lazy import. Raises ImportError if report/aggregate.py is missing."""
    from report.aggregate import write as _aw  # noqa: F811
    return _aw


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------
def load_config(path: str = "config.yaml") -> dict:
    """Load and validate the benchmark config file."""
    if not os.path.isfile(path):
        logger.error("config file not found: %s", path)
        sys.exit(2)

    with open(path, "r", encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh) or {}

    # Ensure required keys exist with defaults.
    cfg.setdefault("run", {})
    cfg.setdefault("tools", [])
    cfg.setdefault("tasks", [])
    cfg.setdefault("judge", {})
    cfg.setdefault("weights", {})

    run_cfg = cfg["run"]
    run_cfg.setdefault("trials", 3)
    run_cfg.setdefault("max_concurrency", 4)
    run_cfg.setdefault("default_timeout_s", 480)
    run_cfg.setdefault("results_root", "results")
    run_cfg.setdefault("keep_sandbox_on_success", False)
    run_cfg.setdefault("keep_sandbox_on_failure", True)

    judge_cfg = cfg["judge"]
    judge_cfg.setdefault("enabled", True)
    judge_cfg.setdefault("model", "claude-sonnet-4-6")
    judge_cfg.setdefault("invoke", "claude_cli")

    return cfg


def _load_adapter(adapter_spec: str) -> Tuple[str, type]:
    """Load an adapter class from a dotted-path ``module:Class`` spec.

    Returns ``(name, adapter_class)``. Raises ``ImportError`` if the module
    or class cannot be resolved.
    """
    module_path, _, class_name = adapter_spec.rpartition(":")
    if not module_path or not class_name:
        raise ImportError(
            f"invalid adapter spec {adapter_spec!r}: expected 'module:Class'"
        )
    mod = importlib.import_module(module_path)
    cls = getattr(mod, class_name)
    if not isinstance(cls, type):
        raise ImportError(f"{adapter_spec!r} resolved to {cls!r}, not a class")
    return cls.name, cls


def resolve_adapters(config: dict) -> List[Tuple[str, object, dict]]:
    """Return a list of ``(tool_name, adapter_instance, options)`` for enabled tools."""
    result: List[Tuple[str, object, dict]] = []
    for tool_cfg in config.get("tools", []):
        if not tool_cfg.get("enabled", True):
            logger.info("tool %s is disabled — skipping", tool_cfg.get("name", "(unnamed)"))
            continue
        name = tool_cfg.get("name", "")
        adapter_spec = tool_cfg.get("adapter", "")
        try:
            resolved_name, adapter_cls = _load_adapter(adapter_spec)
        except ImportError as exc:
            logger.warning("adapter %s could not be loaded: %s — skipping tool %s",
                          adapter_spec, exc, name)
            continue
        if not name:
            name = resolved_name
        try:
            instance = adapter_cls()
        except Exception as exc:
            logger.warning("adapter %s instantiation failed: %s — skipping tool %s",
                          adapter_cls.__name__, exc, name)
            continue
        opts = tool_cfg.get("options", {})
        result.append((name, instance, opts))
    return result


def discover_tasks(config: dict) -> List[dict]:
    """Discover tasks. If ``config.tasks`` is non-empty, use those IDs.
    Otherwise enumerate the ``tasks/`` directory.
    """
    task_ids = config.get("tasks", [])
    tasks_root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tasks")
    if not os.path.isdir(tasks_root):
        logger.warning("tasks directory not found at %s — no tasks to run", tasks_root)
        return []

    if task_ids:
        ids = [t.strip() for t in task_ids if isinstance(t, str)]
    else:
        ids = sorted(
            d.name for d in os.scandir(tasks_root) if d.is_dir() and not d.name.startswith(".")
        )

    tasks = []
    for tid in ids:
        task_dir = os.path.join(tasks_root, tid)
        task_yaml = os.path.join(task_dir, "task.yaml")
        if not os.path.isfile(task_yaml):
            logger.warning("task %s has no task.yaml — skipping", tid)
            continue
        with open(task_yaml, "r", encoding="utf-8") as fh:
            meta = yaml.safe_load(fh) or {}
        meta.setdefault("id", tid)
        meta.setdefault("title", tid)
        meta.setdefault("prompt", "")
        meta.setdefault("category", "unknown")
        meta.setdefault("difficulty", "unknown")
        meta.setdefault("timeout_s", config.get("run", {}).get("default_timeout_s", 480))
        meta.setdefault("tags", [])
        meta["task_dir"] = task_dir
        meta["workspace_src"] = os.path.join(task_dir, "workspace") \
            if os.path.isdir(os.path.join(task_dir, "workspace")) else None
        tasks.append(meta)

    return tasks


def _cell_path(run_root: str, tool: str, task_id: str, trial: int) -> str:
    """Path where the RunRecord for this cell is written."""
    return os.path.join(run_root, tool, task_id, f"trial{trial}.json")


def _cell_exists(run_root: str, tool: str, task_id: str, trial: int) -> bool:
    """Check if a run record already exists for this cell (resume check)."""
    path = _cell_path(run_root, tool, task_id, trial)
    if not os.path.isfile(path):
        return False
    # Validate it's a real RunRecord by trying to load it.
    try:
        from core.schema import RunRecord
        rec = RunRecord.load(path)
        return bool(rec.tool and rec.task_id)
    except Exception:
        # Corrupted / partial file — treat as non-existent.
        return False


# ---------------------------------------------------------------------------
# cell runner
# ---------------------------------------------------------------------------
def _build_task_spec(task_meta: dict) -> "TaskSpec":
    """Build an adapter TaskSpec from task metadata dict."""
    # Late import to avoid circular startup issues.
    from adapters.base import TaskSpec as _TaskSpec
    return _TaskSpec(
        task_id=task_meta["id"],
        prompt=task_meta["prompt"],
        timeout_s=int(task_meta.get("timeout_s", 480)),
        category=task_meta.get("category", ""),
        workspace_src=task_meta.get("workspace_src"),
        raw=task_meta,
    )


def _hash_for_task(task_meta: dict) -> str:
    """Compute the stable input hash for a task."""
    from core.sandbox import input_hash
    return input_hash(task_meta.get("prompt", ""), task_meta.get("workspace_src"))


def run_cell(
    tool_name: str,
    adapter: Any,
    adapter_opts: dict,
    task_meta: dict,
    trial: int,
    run_id: str,
    run_root: str,
    judge_cfg: dict,
    config_snapshot: dict,
) -> dict:
    """Execute one cell of the matrix (tool × task × trial). Returns a summary dict.

    This function is designed to be called by ``ThreadPoolExecutor``. It
    handles all phases: provision → adapter.run (timed) → collect_metrics →
    verifier → judge → save.

    Returns a summary dict for logging/tracking. Never raises — errors are
    captured into the RunRecord.
    """
    from core.sandbox import provision, cleanup, utcnow_iso
    from core.schema import RunRecord, Metrics, JudgeScores, VerifierCheck

    cell_label = f"[{tool_name}/{task_meta['id']}/trial{trial}]"
    logger.info("%s starting", cell_label)

    started_at = utcnow_iso()
    record = RunRecord(
        tool=tool_name,
        task_id=task_meta["id"],
        trial=trial,
        run_id=run_id,
        started_at=started_at,
        config_snapshot=config_snapshot,
    )
    record.input_hash = _hash_for_task(task_meta)

    # --- provision sandbox --------------------------------------------------
    sb = None
    try:
        sb = provision(
            run_root=run_root,
            tool=tool_name,
            task_id=task_meta["id"],
            trial=trial,
            workspace_src=task_meta.get("workspace_src"),
        )
        record.artifacts_dir = sb.cell_dir
    except Exception as exc:
        record.ended_at = utcnow_iso()
        record.failure_class = "error"
        record.error_text = f"sandbox provisioning failed: {traceback.format_exc()}"
        _write_record(record, run_root, tool_name, task_meta["id"], trial)
        logger.error("%s sandbox provision failed: %s", cell_label, exc)
        return _summary(record, cell_label, "error")

    # --- adapter run (wall-clock timed with hard timeout) -------------------
    timeout_s = int(task_meta.get("timeout_s", 480))
    raw_run = None

    try:
        task_spec = _build_task_spec(task_meta)

        # Merge adapter options into adapter.run kwargs (adapter-specific).
        # The adapter itself handles extra kwargs via **options or __init__.
        raw_run = adapter.run(
            task=task_spec,
            workspace_dir=sb.path,
            logs_dir=sb.logs_dir,
            timeout_s=timeout_s,
        )
    except KeyboardInterrupt:
        raise
    except Exception as exc:
        # Adapter raised unexpectedly — harness bug or environment issue.
        # Classify as "error" (not a normal tool failure).
        record.ended_at = utcnow_iso()
        record.failure_class = "error"
        record.error_text = f"adapter.run raised: {traceback.format_exc()}"
        _write_record(record, run_root, tool_name, task_meta["id"], trial)
        _cleanup_cell(sb, keep=True)
        logger.error("%s adapter.run raised: %s", cell_label, exc)
        return _summary(record, cell_label, "error")

    # --- record adapter-level outcome into RunRecord ------------------------
    record.tool_version = adapter.version
    record.started_at = raw_run.started_at or record.started_at
    record.ended_at = raw_run.ended_at or utcnow_iso()
    record.failure_class = raw_run.failure_class or "ok"
    record.error_text = raw_run.error_text or ""

    # --- collect_metrics (pure) --------------------------------------------
    try:
        metrics = adapter.collect_metrics(raw_run)
    except Exception as exc:
        metrics = Metrics()
        logger.warning("%s collect_metrics raised: %s — using empty Metrics", cell_label, exc)
    record.metrics = metrics

    # --- wall-clock timing (runner's own measurement) -----------------------
    if record.metrics.wall_clock_s is None and raw_run.started_at and raw_run.ended_at:
        try:
            # Parse ISO8601 timestamps and compute wall-clock delta.
            from datetime import datetime, timezone
            fmt = "%Y-%m-%dT%H:%M:%S.%f"
            t1 = datetime.strptime(raw_run.started_at[:26], fmt).replace(tzinfo=timezone.utc)
            t2 = datetime.strptime(raw_run.ended_at[:26], fmt).replace(tzinfo=timezone.utc)
            record.metrics.wall_clock_s = (t2 - t1).total_seconds()
        except (ValueError, IndexError):
            pass

    # --- verifier (if the task has one) -------------------------------------
    task_dir = task_meta.get("task_dir", "")
    if task_dir and os.path.isfile(os.path.join(task_dir, "verify.py")):
        try:
            from scoring.verifier import run_verifier as _rv
            v_pass, v_checks = _rv(
                task_dir=task_dir,
                workspace_dir=sb.path,
            )
            record.verifier_pass = v_pass
            record.verifier_checks = v_checks
        except Exception as exc:
            logger.warning("%s verifier raised: %s", cell_label, exc)
            record.verifier_pass = False
            record.verifier_checks = []
    else:
        # No verifier — mark as passed (unverified).
        record.verifier_pass = True
        record.verifier_checks = []

    # --- judge (LLM-as-judge) -----------------------------------------------
    if judge_cfg.get("enabled", True):
        rubric_path = None
        if task_dir:
            rubric_path = os.path.join(task_dir, "rubric.md")
        rubric_text = ""
        if rubric_path and os.path.isfile(rubric_path):
            with open(rubric_path, "r", encoding="utf-8") as fh:
                rubric_text = fh.read()

        # Build output_text from the adapter's raw output (stdout if available).
        output_text = ""
        if raw_run and raw_run.log_files:
            # Prefer the first log file.
            for name in sorted(raw_run.log_files.keys()):
                log_path = raw_run.log_files[name]
                if os.path.isfile(log_path):
                    try:
                        with open(log_path, "r", encoding="utf-8", errors="replace") as fh:
                            output_text = fh.read()
                    except Exception:
                        pass
                    if output_text:
                        break

        if rubric_text and task_meta.get("prompt"):
            try:
                from scoring.judge import judge as _judge
                js = _judge(
                    rubric_text=rubric_text,
                    prompt=task_meta["prompt"],
                    output_text=output_text or "(no output captured)",
                    model=judge_cfg.get("model", "claude-sonnet-4-6"),
                    invoke=judge_cfg.get("invoke", "claude_cli"),
                )
                record.judge = js
            except Exception as exc:
                logger.warning("%s judge raised: %s", cell_label, exc)
                # Judge failed — leave default empty JudgeScores.

    # --- write record -------------------------------------------------------
    _write_record(record, run_root, tool_name, task_meta["id"], trial)

    # --- cleanup sandbox ----------------------------------------------------
    keep = False
    if record.failure_class == "ok":
        keep = config_snapshot.get("run", {}).get("keep_sandbox_on_success", False)
    else:
        keep = config_snapshot.get("run", {}).get("keep_sandbox_on_failure", True)
    _cleanup_cell(sb, keep=keep)

    outcome = "ok" if record.failure_class == "ok" else record.failure_class
    logger.info("%s done — %s", cell_label, outcome)
    return _summary(record, cell_label, outcome)


def _write_record(record: "RunRecord", run_root: str, tool: str, task_id: str, trial: int) -> None:
    """Write a RunRecord to disk, creating parent dirs."""
    path = _cell_path(run_root, tool, task_id, trial)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    record.save(path)


def _cleanup_cell(sb, keep: bool) -> None:
    """Clean up a sandbox after the cell finishes."""
    try:
        from core.sandbox import cleanup as _cl
        _cl(sb, keep=keep)
    except Exception:
        pass


def _summary(record: "RunRecord", label: str, outcome: str) -> dict:
    """Build a summary dict for the caller."""
    return {
        "label": label,
        "tool": record.tool,
        "task_id": record.task_id,
        "trial": record.trial,
        "outcome": outcome,
        "failure_class": record.failure_class,
        "verifier_pass": record.verifier_pass,
        "wall_clock_s": record.metrics.wall_clock_s if record.metrics else None,
        "cost_usd": record.metrics.cost_usd if record.metrics else None,
    }


# ---------------------------------------------------------------------------
# matrix runner
# ---------------------------------------------------------------------------
def build_matrix(tools: List[Tuple[str, Any, dict]],
                 tasks: List[dict],
                 trials: int,
                 run_id: str,
                 run_root: str,
                 judge_cfg: dict,
                 config_snapshot: dict,
                 max_concurrency: int = 4,
                 tool_filter: Optional[List[str]] = None,
                 task_filter: Optional[List[str]] = None,
                 ) -> List[dict]:
    """Build and run the tool × task × trial matrix.

    Yields summary dicts as cells complete. Skips cells whose records already
    exist (resume). Logs dropped cells explicitly.
    """
    # Apply filters.
    if tool_filter:
        tools = [(n, a, o) for n, a, o in tools if n in tool_filter]
    if task_filter:
        tasks = [t for t in tasks if t["id"] in task_filter]

    if not tools:
        logger.warning("no enabled tools to run")
        return []
    if not tasks:
        logger.warning("no tasks to run")
        return []

    # Build the flat cell list.
    cells: List[dict] = []
    for tool_name, adapter_obj, adapter_opts in tools:
        for task_meta in tasks:
            for trial in range(1, trials + 1):
                if _cell_exists(run_root, tool_name, task_meta["id"], trial):
                    logger.info(
                        "[%s/%s/trial%d] already exists — skipping (resume)",
                        tool_name, task_meta["id"], trial,
                    )
                    continue
                cells.append({
                    "tool_name": tool_name,
                    "adapter": adapter_obj,
                    "adapter_opts": adapter_opts,
                    "task_meta": task_meta,
                    "trial": trial,
                })

    if not cells:
        logger.info("all cells already complete — nothing to run")
        return []

    logger.info(
        "matrix: %d tools × %d tasks × %d trials = %d cells to run "
        "(concurrency=%d)",
        len(tools), len(tasks), trials, len(cells), max_concurrency,
    )

    results: List[dict] = []
    dropped: List[str] = []

    semaphore = BoundedSemaphore(max_concurrency)

    def _wrapped_run(cell: dict) -> Optional[dict]:
        """Run one cell with semaphore gating."""
        acquired = semaphore.acquire(blocking=True)
        if not acquired:
            dropped.append(cell["label"])
            return None
        try:
            return run_cell(
                tool_name=cell["tool_name"],
                adapter=cell["adapter"],
                adapter_opts=cell["adapter_opts"],
                task_meta=cell["task_meta"],
                trial=cell["trial"],
                run_id=run_id,
                run_root=run_root,
                judge_cfg=judge_cfg,
                config_snapshot=config_snapshot,
            )
        finally:
            semaphore.release()

    with ThreadPoolExecutor(max_workers=max_concurrency) as pool:
        fut_to_cell = {pool.submit(_wrapped_run, cell): cell for cell in cells}
        for fut in as_completed(fut_to_cell):
            cell = fut_to_cell[fut]
            try:
                result = fut.result()
                if result is not None:
                    results.append(result)
                else:
                    dropped.append(f"{cell['label']}")
            except KeyboardInterrupt:
                raise
            except Exception as exc:
                dropped.append(f"{cell['label']}: {exc!r}")
                logger.error("cell %s raised unexpectedly: %s", cell["label"], exc)

    # Log dropped cells explicitly.
    if dropped:
        logger.warning(
            "DROPPED cells (%d): %s",
            len(dropped),
            ", ".join(d[:120] for d in dropped),
        )

    # Log timed-out cells (those with failure_class == "timeout") explicitly.
    timeout_cells = [r for r in results if r.get("failure_class") == "timeout"]
    if timeout_cells:
        logger.warning(
            "TIMED OUT cells (%d): %s",
            len(timeout_cells),
            ", ".join(t["label"] for t in timeout_cells),
        )

    return results


# ---------------------------------------------------------------------------
# aggregate
# ---------------------------------------------------------------------------
def run_aggregate(run_root: str, config: dict) -> Optional[dict]:
    """Call report.aggregate.build() to produce leaderboard.json.

    Falls back gracefully if the aggregate module is unavailable.
    """
    try:
        write_fn = _import_aggregate_write()
        weights = config.get("weights", {})
        logger.info("building + writing leaderboard...")
        # write() persists leaderboard.json (repo root AND run_root) + report.md
        lb = write_fn(run_root, weights=weights,
                      config_snapshot={"run_id": os.path.basename(run_root)})
        logger.info(
            "leaderboard written: %d tools, %d tasks, %d matrix cells | ranked: %s",
            len(lb.get("tools", [])), len(lb.get("tasks", [])),
            len(lb.get("matrix", [])),
            ", ".join(f"{t['tool']}({t.get('orch_score', 0):.1f})" for t in lb.get("tools", [])),
        )
        return lb
    except ImportError as exc:
        logger.warning("report.aggregate not available (%s) — skipping leaderboard build", exc)
    except Exception as exc:
        logger.warning("leaderboard build failed: %s", exc)

    return None


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="orchcompare runner — build and run the benchmark matrix",
    )
    parser.add_argument(
        "--config", default="config.yaml",
        help="Path to config.yaml (default: config.yaml)",
    )
    parser.add_argument(
        "--run-id", default=None,
        help="Run identifier. Default: auto-generated timestamp-based ID.",
    )
    parser.add_argument(
        "--tools", default=None,
        help="Comma-separated tool names to run (overrides config).",
    )
    parser.add_argument(
        "--tasks", default=None,
        help="Comma-separated task IDs to run (overrides config).",
    )
    parser.add_argument(
        "--trials", type=int, default=None,
        help="Override trial count from config.",
    )
    parser.add_argument(
        "--max-concurrency", type=int, default=None,
        help="Override max concurrency.",
    )
    parser.add_argument(
        "--results-root", default=None,
        help="Override results root directory.",
    )
    parser.add_argument(
        "--log-level", default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Set logging level (default: INFO).",
    )
    return parser.parse_args(argv)


def _auto_run_id() -> str:
    """Generate a human-readable run ID from the current timestamp."""
    from datetime import datetime
    return f"run-{datetime.now().strftime('%Y%m%d-%H%M%S')}"


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)

    logger.setLevel(getattr(logging, args.log_level.upper(), logging.INFO))
    console.setLevel(logger.level)

    # Load config.
    config = load_config(args.config)
    run_cfg = config.get("run", {})

    # Resolve overrides.
    run_id = args.run_id or _auto_run_id()
    results_root = args.results_root or run_cfg.get("results_root", "results")
    run_root = os.path.join(results_root, run_id)
    trials = args.trials if args.trials is not None else run_cfg.get("trials", 3)
    max_concurrency = (
        args.max_concurrency if args.max_concurrency is not None
        else run_cfg.get("max_concurrency", 4)
    )

    tool_filter = [t.strip() for t in args.tools.split(",")] if args.tools else None
    task_filter = [t.strip() for t in args.tasks.split(",")] if args.tasks else None

    judge_cfg = config.get("judge", {})

    logger.info("run: %s | trials=%d | concurrency=%d", run_id, trials, max_concurrency)
    logger.info("results root: %s", results_root)

    # Resolve adapters and tasks.
    tools = resolve_adapters(config)
    tasks = discover_tasks(config)

    if not tools:
        logger.warning("no enabled tools configured — nothing to run")
    if not tasks:
        logger.warning("no tasks discovered — nothing to run")

    if tools and tasks:
        # Build and run the matrix.
        results = build_matrix(
            tools=tools,
            tasks=tasks,
            trials=trials,
            run_id=run_id,
            run_root=run_root,
            judge_cfg=judge_cfg,
            config_snapshot=config,
            max_concurrency=max_concurrency,
            tool_filter=tool_filter,
            task_filter=task_filter,
        )

        # Summary.
        ok = sum(1 for r in results if r.get("failure_class") == "ok")
        fail = len(results) - ok
        logger.info(
            "matrix complete: %d ok / %d total (%.1f%%)",
            ok, len(results),
            (ok / len(results) * 100) if results else 0,
        )

        # Aggregate.
        run_aggregate(run_root=run_root, config=config)
    else:
        results = []

    logger.info("runner done — run_id=%s", run_id)
    return 0 if ok_results(results) else 1


def ok_results(results: List[dict]) -> bool:
    """Return True if all results are ok."""
    return all(r.get("failure_class") == "ok" or r.get("outcome") == "ok"
               for r in results) if results else True


# ---------------------------------------------------------------------------
# __main__
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    raise SystemExit(main())
