"""OpenHands adapter for orchcompare (lane L-C).

OpenHands (https://github.com/All-Hands-AI/OpenHands, formerly OpenDevin) is an
open-source agentic dev platform. It runs interactively (web/CLI) or *headless*
against a single task, and can persist the full agent history as a
**trajectory** JSON file. This adapter drives the headless entrypoint and parses
the trajectory into the unified `Metrics`.

--------------------------------------------------------------------------------
Install
--------------------------------------------------------------------------------
The Python package on PyPI is `openhands-ai` (the import package is `openhands`).

    pip install openhands-ai

OpenHands also has heavy runtime deps (it usually spins up a Docker sandbox per
run). For a fully containerized run you can instead use the published image, e.g.

    docker run -it --rm --pull=always \
        -e SANDBOX_RUNTIME_CONTAINER_IMAGE=docker.all-hands.dev/all-hands-ai/runtime:<ver>-nikolaik \
        -e LLM_MODEL="$LLM_MODEL" -e LLM_API_KEY="$LLM_API_KEY" \
        -e SAVE_TRAJECTORY_PATH=/workspace/trajectory.json \
        -v /var/run/docker.sock:/var/run/docker.sock \
        -v "$WORKSPACE":/workspace \
        docker.all-hands.dev/all-hands-ai/openhands:<ver> \
        python -m openhands.core.main -t "<task>"

--------------------------------------------------------------------------------
Headless invocation (confirmed against tag 0.39.0)
--------------------------------------------------------------------------------
The classic headless entrypoint is:

    python -m openhands.core.main -t "<task>" -d <workspace_dir>

Relevant CLI flags (openhands/core/config/utils.py::get_parser):
    -t/--task         the task string for the agent to perform
    -f/--file         path to a file containing the task (overrides -t)
    -d/--directory    the working directory for the agent
    -i/--max-iterations  iteration cap
    -b/--max-budget-per-task  dollar budget cap
    -v/--version      print version and exit

There is **no CLI flag** for the trajectory path. It is supplied via config
(`save_trajectory_path` in config.toml's [core] section) or the corresponding
env var `SAVE_TRAJECTORY_PATH`. If it points at a directory the file is named
`<session_id>.json`; if it points at a file, that exact path is written
(openhands/core/main.py around the `config.save_trajectory_path` block).

Required env (LLM is configured purely from env / config.toml):
    LLM_MODEL     e.g. "anthropic/claude-sonnet-4-6" or "gpt-4o"
    LLM_API_KEY   the provider key
    LLM_BASE_URL  optional, for self-hosted / proxy endpoints
We additionally set SAVE_TRAJECTORY_PATH so the trajectory lands in logs_dir.

TODO-CONFIRM: OpenHands is a fast-moving project. `main` has migrated to a new
"V1" app-server architecture; the `openhands.core.main` headless entrypoint and
the trajectory schema below are confirmed against the 0.x line (tag 0.39.0),
which is what `pip install openhands-ai` resolved to at the time of writing.
Re-confirm the entrypoint + flags against the installed version before a live
benchmark run.

--------------------------------------------------------------------------------
Trajectory format (confirmed: openhands/events/serialization/event.py @ 0.39.0)
--------------------------------------------------------------------------------
The trajectory file is a **JSON list** of event dicts (controller.get_trajectory
-> [event_to_trajectory(e) for e in state.history]; json.dump(list, indent=4)).

Each event is either an ACTION or an OBSERVATION:

  Action event:
    {
      "id": 3,
      "timestamp": "2026-06-20T10:00:02.100000",
      "source": "agent",
      "message": "...",
      "action": "run" | "edit" | "read" | "write" | "delegate" | ...,
      "args": { ...action-specific... },
      "tool_call_metadata": {...},          # present when tool-calling
      "llm_metrics": { ... see below ... }  # present on the LLM-producing event
    }

  Observation event:
    {
      "id": 4,
      "timestamp": "...",
      "source": "agent" | "user" | "environment",
      "observation": "run" | "read" | ...,
      "content": "...",
      "extras": {...},
      "success": true                       # for CmdOutputObservation
    }

`llm_metrics` is the serialization of openhands.llm.metrics.Metrics.get():
    {
      "accumulated_cost": 0.1234,
      "accumulated_token_usage": {
          "model": "...", "prompt_tokens": N, "completion_tokens": N,
          "cache_read_tokens": N, "cache_write_tokens": N,
          "context_window": N, "per_turn_token": N, "response_id": "..."
      },
      "costs": [{"model": "...", "cost": 0.01}, ...],
      "response_latencies": [...],
      "token_usages": [{ ...same shape as accumulated_token_usage... }, ...]
    }

Token / cost extraction strategy:
  * cost      -> max accumulated_cost across events (it is cumulative).
  * tokens    -> accumulated_token_usage on the latest event that carries metrics
                 (prompt/completion/cache read tokens); fall back to summing
                 per-call token_usages if no accumulated figure is present.

The DELEGATE action ("delegate", from AgentDelegateAction) is the only place
OpenHands spawns a sub-agent; we count those for `subagents_spawned`.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from typing import Any, Optional

from adapters.base import OrchestratorAdapter, RawRun, TaskSpec
from core import pricing
from core.schema import Metrics

# action "names" that represent the agent invoking a tool / taking a step.
# Observation events and the no-op "message"/"system"/"change_agent_state"
# bookkeeping actions are not real tool calls.
_NON_TOOL_ACTIONS = {"message", "system", "change_agent_state", "null", "noop"}
_DELEGATE_ACTIONS = {"delegate"}


def _utcnow_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


class OpenHandsAdapter(OrchestratorAdapter):
    """Drive OpenHands headless and parse its trajectory JSON."""

    name = "openhands"

    def __init__(self, options: Optional[dict[str, Any]] = None) -> None:
        opts = dict(options or {})
        # LLM model OpenHands should use (also exported as LLM_MODEL).
        self.model: str = opts.get("model", os.environ.get("LLM_MODEL", ""))
        # filename (relative to logs_dir) for the trajectory.
        self.save_trajectory: str = opts.get(
            "save_trajectory", "openhands_trajectory.json"
        )
        # optional explicit workspace mount path inside a container (Docker mode).
        self.workspace_mount: Optional[str] = opts.get("workspace_mount")
        # max agent iterations (safety cap); None -> OpenHands default.
        self.max_iterations: Optional[int] = opts.get("max_iterations")
        self.options = opts

    # ------------------------------------------------------------------ version
    @property
    def version(self) -> str:
        """Best-effort version: `openhands --version`, else `pip show`."""
        exe = shutil.which("openhands")
        if exe:
            try:
                out = subprocess.run(
                    [exe, "--version"],
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                txt = (out.stdout or out.stderr).strip()
                if txt:
                    return txt.splitlines()[0].strip()
            except Exception:
                pass
        # try the module's --version flag
        try:
            out = subprocess.run(
                [sys.executable, "-m", "openhands.core.main", "--version"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            txt = (out.stdout or out.stderr).strip()
            if txt:
                return txt.splitlines()[0].strip()
        except Exception:
            pass
        # fall back to pip metadata
        try:
            import importlib.metadata as md

            for dist in ("openhands-ai", "openhands"):
                try:
                    return md.version(dist)
                except md.PackageNotFoundError:
                    continue
        except Exception:
            pass
        return "unknown"

    # ---------------------------------------------------------------- healthcheck
    def healthcheck(self) -> tuple[bool, str]:
        try:
            import importlib.util

            if importlib.util.find_spec("openhands") is None:
                return False, "openhands package not importable (pip install openhands-ai)"
        except Exception as exc:  # pragma: no cover - defensive
            return False, f"openhands import probe failed: {exc}"
        if not (self.model or os.environ.get("LLM_MODEL")):
            return False, "LLM_MODEL not set"
        if not os.environ.get("LLM_API_KEY"):
            return False, "LLM_API_KEY not set"
        return True, ""

    # ----------------------------------------------------------------------- run
    def run(self, task: TaskSpec, workspace_dir: str, logs_dir: str,
            timeout_s: int) -> RawRun:
        os.makedirs(logs_dir, exist_ok=True)
        traj_path = os.path.join(logs_dir, self.save_trajectory)
        stdout_path = os.path.join(logs_dir, "openhands_stdout.txt")

        raw = RawRun(
            workspace_dir=workspace_dir,
            logs_dir=logs_dir,
            log_files={"trajectory": traj_path, "stdout": stdout_path},
            started_at=_utcnow_iso(),
        )

        # Is OpenHands even installed? If not, classify and bail (do NOT raise).
        import importlib.util

        if importlib.util.find_spec("openhands") is None and not shutil.which("openhands"):
            raw.ended_at = _utcnow_iso()
            raw.exit_ok = False
            raw.failure_class = "error"
            raw.error_text = (
                "OpenHands is not installed. Install with `pip install openhands-ai` "
                "(import package `openhands`), or run the Docker image. The "
                "openhands tool is disabled by default in config.yaml, so this is "
                "an acceptable skip."
            )
            return raw

        env = os.environ.copy()
        model = self.model or env.get("LLM_MODEL", "")
        if model:
            env["LLM_MODEL"] = model
        # OpenHands reads the trajectory destination from this env / config key.
        env["SAVE_TRAJECTORY_PATH"] = traj_path

        cmd = [
            sys.executable,
            "-m",
            "openhands.core.main",
            "-t",
            task.prompt,
            "-d",
            workspace_dir,
        ]
        if self.max_iterations is not None:
            cmd += ["-i", str(self.max_iterations)]

        try:
            with open(stdout_path, "w", encoding="utf-8") as fh:
                proc = subprocess.run(
                    cmd,
                    cwd=workspace_dir,
                    env=env,
                    stdout=fh,
                    stderr=subprocess.STDOUT,
                    timeout=timeout_s,
                    text=True,
                )
            raw.ended_at = _utcnow_iso()
            raw.exit_ok = proc.returncode == 0
            if proc.returncode != 0:
                raw.failure_class = "crashed"
                raw.error_text = (
                    f"openhands.core.main exited {proc.returncode}; "
                    f"see {stdout_path}"
                )
            elif not os.path.exists(traj_path):
                # ran clean but produced no trajectory — treat as error so the
                # cell isn't silently scored on an empty parse.
                raw.failure_class = "error"
                raw.error_text = (
                    "OpenHands exited 0 but no trajectory was written at "
                    f"{traj_path}. Check SAVE_TRAJECTORY_PATH support in this "
                    "version (TODO-CONFIRM)."
                )
        except subprocess.TimeoutExpired:
            raw.ended_at = _utcnow_iso()
            raw.exit_ok = False
            raw.failure_class = "timeout"
            raw.error_text = f"OpenHands exceeded timeout of {timeout_s}s"
        except Exception as exc:  # pragma: no cover - unexpected harness path
            raw.ended_at = _utcnow_iso()
            raw.exit_ok = False
            raw.failure_class = "error"
            raw.error_text = f"failed to launch OpenHands: {exc}"

        return raw

    # ------------------------------------------------------------- collect_metrics
    def collect_metrics(self, raw: RawRun) -> Metrics:
        """PURE parse of the OpenHands trajectory JSON list. No I/O beyond
        reading the already-written trajectory file."""
        m = Metrics()
        traj_path = (raw.log_files or {}).get("trajectory")
        if not traj_path or not os.path.exists(traj_path):
            m.extra["openhands_note"] = "no trajectory file"
            return m

        try:
            with open(traj_path, "r", encoding="utf-8") as fh:
                events = json.load(fh)
        except Exception as exc:
            m.extra["openhands_parse_error"] = str(exc)
            return m

        # The trajectory is a list; tolerate the {"entries": [...]} wrapper too.
        if isinstance(events, dict):
            events = events.get("entries") or events.get("history") or []
        if not isinstance(events, list):
            m.extra["openhands_note"] = "unexpected trajectory shape"
            return m

        tool_calls = 0
        delegates = 0
        first_action_ts: Optional[str] = None
        first_ts: Optional[str] = None
        last_metrics: Optional[dict] = None
        max_accumulated_cost: Optional[float] = None
        summed_in = summed_out = summed_cache = 0
        any_per_call = False
        model_reported = self.model or ""

        for ev in events:
            if not isinstance(ev, dict):
                continue
            ts = ev.get("timestamp")
            if ts and first_ts is None:
                first_ts = ts

            action = ev.get("action")
            if action is not None:
                if action in _DELEGATE_ACTIONS:
                    delegates += 1
                if action not in _NON_TOOL_ACTIONS:
                    tool_calls += 1
                    if ts and first_action_ts is None:
                        first_action_ts = ts

            lm = ev.get("llm_metrics")
            if isinstance(lm, dict):
                last_metrics = lm
                acc_cost = lm.get("accumulated_cost")
                if isinstance(acc_cost, (int, float)):
                    max_accumulated_cost = (
                        acc_cost if max_accumulated_cost is None
                        else max(max_accumulated_cost, acc_cost)
                    )
                for usage in lm.get("token_usages", []) or []:
                    if isinstance(usage, dict):
                        any_per_call = True
                        summed_in += int(usage.get("prompt_tokens", 0) or 0)
                        summed_out += int(usage.get("completion_tokens", 0) or 0)
                        summed_cache += int(usage.get("cache_read_tokens", 0) or 0)
                        if not model_reported and usage.get("model"):
                            model_reported = usage["model"]

        m.tool_calls = tool_calls
        m.subagents_spawned = delegates if delegates > 0 else None

        # tokens: prefer the latest accumulated_token_usage; else sum per-call.
        acc = None
        if isinstance(last_metrics, dict):
            acc = last_metrics.get("accumulated_token_usage")
        if isinstance(acc, dict) and any(
            int(acc.get(k, 0) or 0) for k in
            ("prompt_tokens", "completion_tokens", "cache_read_tokens")
        ):
            m.tokens_in = int(acc.get("prompt_tokens", 0) or 0)
            m.tokens_out = int(acc.get("completion_tokens", 0) or 0)
            m.tokens_cache = int(acc.get("cache_read_tokens", 0) or 0)
            if not model_reported and acc.get("model"):
                model_reported = acc["model"]
        elif any_per_call:
            m.tokens_in = summed_in
            m.tokens_out = summed_out
            m.tokens_cache = summed_cache

        if model_reported:
            m.model_reported = model_reported

        # cost: prefer OpenHands' own accumulated_cost; else compute via pricing.
        if max_accumulated_cost is not None:
            m.cost_usd = round(float(max_accumulated_cost), 6)
        elif (m.tokens_in is not None or m.tokens_out is not None) and model_reported:
            m.cost_usd = pricing.cost_usd(
                model_reported,
                m.tokens_in or 0,
                m.tokens_out or 0,
                m.tokens_cache or 0,
            )

        # time to first action: delta between first event and first action.
        ttfa = _ts_delta(first_ts, first_action_ts)
        if ttfa is not None:
            m.time_to_first_action_s = ttfa

        m.extra["openhands_event_count"] = len(events)
        if delegates:
            m.extra["openhands_delegate_actions"] = delegates
        return m


def _parse_ts(ts: Optional[str]):
    if not ts or not isinstance(ts, str):
        return None
    from datetime import datetime

    s = ts.strip()
    # tolerate trailing 'Z'
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def _ts_delta(start: Optional[str], end: Optional[str]) -> Optional[float]:
    a, b = _parse_ts(start), _parse_ts(end)
    if a is None or b is None:
        return None
    try:
        return max(0.0, (b - a).total_seconds())
    except Exception:
        return None
