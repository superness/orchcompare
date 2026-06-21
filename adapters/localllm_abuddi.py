"""L-B adapter: localllm-abuddi (ABUDDI/maestro DeepSeek orchestrator).

Drives the localllm-abuddi FastAPI service: create a session (POST /sessions),
then stream a chat turn (POST /sessions/{id}/chat) as Server-Sent Events. The
ABUDDI backend triages each turn and, for complex tasks, DELEGATES to sub-agent
child sessions — that delegation progress is surfaced verbatim on the SSE stream
as `subagent` events. We capture the raw event stream to a JSONL log and parse
it (purely) into the unified Metrics.

SSE wire shapes emitted by the service (see localllm-abuddi/server.py `_sse`,
engine.py `chat_session`, agent_orchestrator.py `_emit`):

    event: token       data: {"text": "..."}
    event: subagent    data: {"phase": "start", "subtasks": [{"name","hat"},...]}
    event: subagent    data: {"phase": "spawned"|"thinking"|"token"|"tool"|
                                       "done"|"failed",
                               "name": ..., "hat": ..., "depth": <int>,
                               "session_id": ..., ...}
    event: tool_call   data: {"name": ..., "args": {...}}
    event: tool_result data: {"name": ..., "result": ...}
    event: ask         data: {"question": ...}
    event: done        data: {"response": "..."}          # may carry "usage"
    event: error       data: {"message": "..."}

The live `done` event carries `{"response": ...}`; some backend configurations
additionally attach a `usage` block (prompt_tokens/completion_tokens or
input/output). We parse it defensively and fall back to None when absent.

Each consumed event is stamped with a wall-clock `_recv_at` (epoch seconds)
before being written to the log, so `collect_metrics` can derive
time_to_first_action_s without depending on server-side timestamps.

`collect_metrics()` is PURE: it only reads abuddi_events.jsonl, so it is unit
tested against tests/fixtures/localllm/events.jsonl with no live service.
"""
from __future__ import annotations

import json
import os
import time
from typing import Optional

import httpx

from adapters.base import OrchestratorAdapter, RawRun, TaskSpec
from core.pricing import cost_usd
from core.sandbox import utcnow_iso
from core.schema import Metrics

# Sub-agent lifecycle phases (agent_orchestrator.py _emit).
_SPAWN_PHASES = {"spawned"}
_END_PHASES = {"done", "failed"}
_ACTION_EVENTS = {"token", "tool_call", "subagent"}


def _parse_sse_stream(resp: httpx.Response):
    """Yield (event_name, data_obj) tuples from an httpx streaming response.

    SSE frames are blank-line separated. Each frame has `event:` and `data:`
    lines (the service emits exactly one data line per frame). We tolerate
    multi-line data by concatenation.
    """
    event_name = None
    data_lines: list[str] = []
    for line in resp.iter_lines():
        if line == "":  # frame boundary
            if data_lines:
                raw = "\n".join(data_lines)
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    data = {"_raw": raw}
                yield (event_name or "message", data)
            event_name = None
            data_lines = []
            continue
        if line.startswith(":"):  # SSE comment / keep-alive
            continue
        if line.startswith("event:"):
            event_name = line[len("event:"):].strip()
        elif line.startswith("data:"):
            data_lines.append(line[len("data:"):].lstrip())
    # flush any trailing frame not followed by a blank line
    if data_lines:
        raw = "\n".join(data_lines)
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = {"_raw": raw}
        yield (event_name or "message", data)


class LocalLLMAbuddiAdapter(OrchestratorAdapter):
    name = "localllm-abuddi"

    def __init__(self, base_url: str = "http://localhost:8000",
                 model: Optional[str] = None, **options):
        self.base_url = (base_url or "http://localhost:8000").rstrip("/")
        self.model = model
        self.options = options

    # ---- identity / health ------------------------------------------------
    @property
    def version(self) -> str:
        for path in ("/health", "/"):
            try:
                r = httpx.get(self.base_url + path, timeout=5.0)
                if r.status_code == 200:
                    try:
                        body = r.json()
                        if isinstance(body, dict):
                            v = (body.get("version") or body.get("service")
                                 or body.get("status"))
                            if v:
                                return str(v)
                    except Exception:
                        pass
                    return "unknown"
            except Exception:
                continue
        return "unknown"

    def healthcheck(self) -> tuple[bool, str]:
        try:
            r = httpx.get(self.base_url + "/", timeout=5.0)
            up = r.status_code < 500
            return up, f"GET {self.base_url}/ -> {r.status_code}"
        except Exception as exc:
            return False, f"GET {self.base_url}/ failed: {exc}"

    # ---- run --------------------------------------------------------------
    def run(self, task: TaskSpec, workspace_dir: str, logs_dir: str,
            timeout_s: int) -> RawRun:
        os.makedirs(logs_dir, exist_ok=True)
        events_path = os.path.join(logs_dir, "abuddi_events.jsonl")

        raw = RawRun(workspace_dir=workspace_dir, logs_dir=logs_dir)
        raw.log_files["events"] = events_path
        raw.started_at = utcnow_iso()
        start_mono = time.time()

        # 1) Create a session bound to the sandbox working directory.
        #    server.py CreateSessionRequest uses `working_dir`; chat uses `message`.
        session_body: dict = {
            "backend": "abuddi-deepseek",
            "working_dir": workspace_dir,
        }
        if self.model:
            session_body["model"] = self.model

        session_id = None
        try:
            with httpx.Client(timeout=30.0) as client:
                r = client.post(self.base_url + "/sessions", json=session_body)
                r.raise_for_status()
                session_id = (r.json() or {}).get("id")
        except Exception as exc:
            raw.ended_at = utcnow_iso()
            raw.exit_ok = False
            raw.failure_class = "error"
            raw.error_text = f"session create failed: {exc}"
            # touch the log so collect_metrics has a (empty) file to read
            open(events_path, "a", encoding="utf-8").close()
            return raw

        if not session_id:
            raw.ended_at = utcnow_iso()
            raw.exit_ok = False
            raw.failure_class = "error"
            raw.error_text = "session create returned no id"
            open(events_path, "a", encoding="utf-8").close()
            return raw

        raw.extra["session_id"] = session_id

        # 2) Stream the chat turn, persisting every raw event as one JSONL line.
        chat_url = f"{self.base_url}/sessions/{session_id}/chat"
        chat_body = {"message": task.prompt}

        saw_done = False
        saw_error = False
        error_text = ""
        timed_out = False

        try:
            with open(events_path, "w", encoding="utf-8") as log:
                with httpx.Client(timeout=httpx.Timeout(timeout_s, read=timeout_s)) as client:
                    with client.stream("POST", chat_url, json=chat_body) as resp:
                        resp.raise_for_status()
                        for event_name, data in _parse_sse_stream(resp):
                            record = {
                                "event": event_name,
                                "data": data,
                                "_recv_at": time.time(),
                            }
                            log.write(json.dumps(record, ensure_ascii=False) + "\n")
                            log.flush()
                            if event_name == "done":
                                saw_done = True
                                break
                            if event_name == "error":
                                saw_error = True
                                if isinstance(data, dict):
                                    error_text = str(data.get("message", ""))
                                break
                            if time.time() - start_mono > timeout_s:
                                timed_out = True
                                break
        except httpx.TimeoutException as exc:
            timed_out = True
            error_text = f"chat stream timed out: {exc}"
        except Exception as exc:
            saw_error = True
            error_text = f"chat stream failed: {exc}"

        raw.ended_at = utcnow_iso()

        if timed_out:
            raw.exit_ok = False
            raw.failure_class = "timeout"
            raw.error_text = error_text or f"timed out after {timeout_s}s"
        elif saw_error:
            raw.exit_ok = False
            raw.failure_class = "error"
            raw.error_text = error_text or "stream emitted error event"
        elif saw_done:
            raw.exit_ok = True
            raw.failure_class = "ok"
        else:
            # Stream ended without a terminal done/error event.
            raw.exit_ok = False
            raw.failure_class = "crashed"
            raw.error_text = "stream ended without done/error event"

        return raw

    # ---- metrics (PURE) ---------------------------------------------------
    def collect_metrics(self, raw: RawRun) -> Metrics:
        m = Metrics()
        path = raw.log_files.get("events")
        if not path or not os.path.exists(path):
            return m

        events: list[dict] = []
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue

        if not events:
            return m

        # ---- orchestration: subagents / parallel_peak / max_depth ----------
        spawned_sessions: set = set()
        max_depth = 0
        saw_subagent = False
        active = 0
        parallel_peak = 0
        # fall back to a synthetic id when a phase event omits session_id, so
        # spawn/end still balance per (name, depth).
        synthetic_idx = 0

        for evt in events:
            if evt.get("event") != "subagent":
                continue
            saw_subagent = True
            data = evt.get("data") or {}
            phase = data.get("phase")
            depth = data.get("depth")
            if isinstance(depth, int) and depth > max_depth:
                max_depth = depth

            sid = data.get("session_id")
            if phase in _SPAWN_PHASES:
                if not sid:
                    synthetic_idx += 1
                    sid = f"__synthetic_{synthetic_idx}"
                spawned_sessions.add(sid)
                active += 1
                parallel_peak = max(parallel_peak, active)
            elif phase in _END_PHASES:
                if active > 0:
                    active -= 1

        # ---- tool calls ----------------------------------------------------
        tool_calls = 0
        saw_tool_event = False
        for evt in events:
            ev = evt.get("event")
            if ev == "tool_call":
                saw_tool_event = True
                tool_calls += 1
            elif ev == "subagent":
                data = evt.get("data") or {}
                # sub-agent tool usage surfaces as phase == "tool"
                if data.get("phase") == "tool":
                    saw_tool_event = True
                    tool_calls += 1

        # ---- tokens / model from the final done event ----------------------
        tokens_in = tokens_out = tokens_cache = None
        model = self.model or ""
        for evt in events:
            if evt.get("event") != "done":
                continue
            data = evt.get("data") or {}
            usage = data.get("usage")
            if isinstance(usage, dict):
                tokens_in = _pick_int(usage, "prompt_tokens", "input_tokens",
                                      "input", "tokens_in")
                tokens_out = _pick_int(usage, "completion_tokens", "output_tokens",
                                       "output", "tokens_out")
                tokens_cache = _pick_int(usage, "cache_read_tokens",
                                         "cache_tokens", "tokens_cache",
                                         "prompt_cache_hit_tokens")
            mdl = data.get("model") or data.get("model_reported")
            if mdl and not model:
                model = str(mdl)

        # ---- time_to_first_action_s ----------------------------------------
        ttfa = None
        start_recv = None
        first_action = None
        for evt in events:
            recv = evt.get("_recv_at")
            if not isinstance(recv, (int, float)):
                continue
            if start_recv is None:
                start_recv = recv
            if first_action is None and evt.get("event") in _ACTION_EVENTS:
                first_action = recv
        if start_recv is not None and first_action is not None:
            ttfa = round(max(0.0, first_action - start_recv), 6)

        # ---- assemble ------------------------------------------------------
        m.subagents_spawned = len(spawned_sessions) if saw_subagent else None
        m.parallel_peak = parallel_peak if saw_subagent else None
        m.max_depth = max_depth if (saw_subagent and max_depth) else (
            0 if saw_subagent else None)
        m.tool_calls = tool_calls if saw_tool_event else None
        m.tokens_in = tokens_in
        m.tokens_out = tokens_out
        m.tokens_cache = tokens_cache
        m.time_to_first_action_s = ttfa

        if model:
            m.model_reported = model
        # cost only when we actually have token counts and a priceable model.
        if model and (tokens_in is not None or tokens_out is not None):
            m.cost_usd = cost_usd(model, tokens_in or 0, tokens_out or 0,
                                  tokens_cache or 0)

        return m


def _pick_int(d: dict, *keys: str) -> Optional[int]:
    """Return the first present key coerced to int, else None."""
    for k in keys:
        if k in d and d[k] is not None:
            try:
                return int(d[k])
            except (TypeError, ValueError):
                continue
    return None
