"""L-A adapter: Claude Code CLI (+ superpowers) headless orchestrator.

Drives `claude -p` against a seeded workspace with bypassed permissions, then
parses the session .jsonl transcript Claude Code writes under
`~/.claude/projects/<encoded-workspace-path>/<session-id>.jsonl`.

The transcript is JSON Lines: each line is one event (user/assistant message or
tool_result). Assistant messages carry a `message.usage` object with
input_tokens / output_tokens / cache_read_input_tokens / cache_creation_input_tokens
and a `message.model`. Tool calls appear as `tool_use` content blocks; subagents
are `tool_use` blocks with name == "Task".

collect_metrics() is PURE — it only reads the recorded .jsonl, so it is unit
tested against tests/fixtures/claude/session.jsonl with no live CLI.
"""
from __future__ import annotations

import glob
import json
import os
import re
import subprocess
from typing import Optional

from adapters.base import OrchestratorAdapter, RawRun, TaskSpec
from core.pricing import cost_usd
from core.sandbox import utcnow_iso
from core.schema import Metrics


def _encode_project_path(path: str) -> str:
    """Mirror Claude Code's project-dir encoding.

    Claude replaces every character that is not alphanumeric with '-'. So
    `C:\\github\\orchcompare\\runs\\r1` -> `C--github-orchcompare-runs-r1`
    (drive colon + each separator each become a single '-'). We normalize to an
    absolute path first so the encoding matches what the CLI actually wrote.
    """
    abspath = os.path.abspath(path)
    return re.sub(r"[^A-Za-z0-9]", "-", abspath)


def _newest_session_jsonl(workspace_dir: str) -> Optional[str]:
    """Locate the newest session transcript for this workspace, if any.

    Tries the exact encoded dir first, then falls back to a glob that tolerates
    minor encoding differences (e.g. doubled separators) by suffix-matching the
    workspace tail.
    """
    projects_root = os.path.join(os.path.expanduser("~"), ".claude", "projects")
    if not os.path.isdir(projects_root):
        return None

    candidates: list[str] = []
    encoded = _encode_project_path(workspace_dir)
    exact_dir = os.path.join(projects_root, encoded)
    if os.path.isdir(exact_dir):
        candidates.extend(glob.glob(os.path.join(exact_dir, "*.jsonl")))

    if not candidates:
        # Fallback: match any project dir whose name ends with the encoded tail
        # of the workspace (last 2 path components), then take newest .jsonl.
        tail = _encode_project_path(
            os.path.join(*os.path.abspath(workspace_dir).split(os.sep)[-2:])
        ).strip("-")
        if tail:
            for d in glob.glob(os.path.join(projects_root, f"*{tail}*")):
                candidates.extend(glob.glob(os.path.join(d, "*.jsonl")))

    if not candidates:
        return None
    return max(candidates, key=os.path.getmtime)


class ClaudeSuperpowersAdapter(OrchestratorAdapter):
    name = "claude"

    @property
    def version(self) -> str:
        try:
            out = subprocess.run(
                ["claude", "--version"],
                capture_output=True, text=True, timeout=15,
            )
            v = (out.stdout or out.stderr or "").strip()
            return v or "unknown"
        except Exception:
            return "unknown"

    def run(self, task: TaskSpec, workspace_dir: str, logs_dir: str,
            timeout_s: int) -> RawRun:
        os.makedirs(logs_dir, exist_ok=True)
        stdout_path = os.path.join(logs_dir, "claude_stdout.txt")

        raw = RawRun(workspace_dir=workspace_dir, logs_dir=logs_dir)
        raw.started_at = utcnow_iso()

        cmd = [
            "claude", "-p", task.prompt,
            "--add-dir", workspace_dir,
            "--permission-mode", "bypassPermissions",
            "--allowed-tools=all",
        ]

        proc = None
        timed_out = False
        try:
            proc = subprocess.run(
                cmd,
                cwd=workspace_dir,
                capture_output=True,
                text=True,
                timeout=timeout_s,
            )
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            # Persist whatever output was captured before the timeout.
            stdout = (exc.stdout or "")
            stderr = (exc.stderr or "")
            if isinstance(stdout, bytes):
                stdout = stdout.decode("utf-8", "replace")
            if isinstance(stderr, bytes):
                stderr = stderr.decode("utf-8", "replace")
            with open(stdout_path, "w", encoding="utf-8") as fh:
                fh.write(stdout)
                if stderr:
                    fh.write("\n--- STDERR ---\n")
                    fh.write(stderr)
            raw.ended_at = utcnow_iso()
            raw.exit_ok = False
            raw.failure_class = "timeout"
            raw.error_text = f"claude CLI timed out after {timeout_s}s"
        except FileNotFoundError as exc:
            # Harness/environment problem (claude not installed). Classify as
            # error rather than raising so the runner can record the cell.
            raw.ended_at = utcnow_iso()
            raw.exit_ok = False
            raw.failure_class = "error"
            raw.error_text = f"claude CLI not found: {exc}"
            with open(stdout_path, "w", encoding="utf-8") as fh:
                fh.write(raw.error_text)
        else:
            with open(stdout_path, "w", encoding="utf-8") as fh:
                fh.write(proc.stdout or "")
                if proc.stderr:
                    fh.write("\n--- STDERR ---\n")
                    fh.write(proc.stderr)
            raw.ended_at = utcnow_iso()
            raw.exit_ok = proc.returncode == 0
            if proc.returncode == 0:
                raw.failure_class = "ok"
            else:
                raw.failure_class = "crashed"
                raw.error_text = (
                    f"claude exited {proc.returncode}: "
                    f"{(proc.stderr or '').strip()[:500]}"
                )

        raw.log_files["stdout"] = stdout_path

        # Locate the session transcript Claude Code wrote for this workspace.
        session = _newest_session_jsonl(workspace_dir)
        if session:
            raw.log_files["session_jsonl"] = session
        else:
            # Heuristic fallback: scrape a session id from stdout (some output
            # modes echo "session id: <uuid>") and record where we'd expect it.
            text = ""
            if os.path.exists(stdout_path):
                with open(stdout_path, "r", encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
            m = re.search(
                r"session[_ ]?id[\"'\s:=]+([0-9a-fA-F-]{8,})", text
            )
            if m:
                sid = m.group(1)
                expected = os.path.join(
                    os.path.expanduser("~"), ".claude", "projects",
                    _encode_project_path(workspace_dir), f"{sid}.jsonl",
                )
                raw.extra["session_id"] = sid
                raw.log_files["session_jsonl"] = expected
            # else: collect_metrics will return a near-empty Metrics.

        if timed_out:
            # nothing extra; failure_class already set
            pass
        return raw

    def collect_metrics(self, raw: RawRun) -> Metrics:
        m = Metrics()
        path = raw.log_files.get("session_jsonl")
        if not path or not os.path.exists(path):
            return m

        tokens_in = tokens_out = tokens_cache = 0
        saw_usage = False
        tool_calls = 0
        subagents = 0
        max_depth = 0
        model = ""

        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    evt = json.loads(line)
                except json.JSONDecodeError:
                    continue

                msg = evt.get("message")
                if not isinstance(msg, dict):
                    msg = evt  # some lines put usage/model at top level

                usage = msg.get("usage") if isinstance(msg, dict) else None
                if isinstance(usage, dict):
                    saw_usage = True
                    tokens_in += int(usage.get("input_tokens") or 0)
                    tokens_out += int(usage.get("output_tokens") or 0)
                    tokens_cache += int(usage.get("cache_read_input_tokens") or 0)
                    tokens_cache += int(usage.get("cache_creation_input_tokens") or 0)

                mdl = msg.get("model") if isinstance(msg, dict) else None
                if mdl and not model:
                    model = mdl

                # Count tool_use blocks in assistant message content.
                content = msg.get("content") if isinstance(msg, dict) else None
                if isinstance(content, list):
                    for block in content:
                        if isinstance(block, dict) and block.get("type") == "tool_use":
                            tool_calls += 1
                            if block.get("name") == "Task":
                                subagents += 1

                # max_depth: honor an explicit depth field if the transcript
                # records one (sidechain nesting), else derived below.
                depth = evt.get("depth")
                if isinstance(depth, int) and depth > max_depth:
                    max_depth = depth

        if saw_usage:
            m.tokens_in = tokens_in
            m.tokens_out = tokens_out
            m.tokens_cache = tokens_cache
        m.tool_calls = tool_calls if tool_calls else (0 if saw_usage else None)
        m.subagents_spawned = subagents
        if max_depth:
            m.max_depth = max_depth
        elif subagents:
            m.max_depth = 1
        else:
            m.max_depth = None

        if model:
            m.model_reported = model
            m.cost_usd = cost_usd(model, tokens_in, tokens_out, tokens_cache)

        return m
