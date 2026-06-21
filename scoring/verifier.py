"""L-D Scoring: hard verifier.

Runs a task's ``verify.py`` as a subprocess with CWD set to the finished
sandbox (``workspace_dir``). The script must print exactly one JSON object to
stdout of the shape::

    {"checks": [{"name": ..., "passed": ..., "detail": ...}], "passed": bool}

and exit 0 (overall pass) or non-zero (overall fail).

``run_verifier`` is robust: extra stdout noise is tolerated (we extract the
last/largest JSON object), and any crash/timeout/unparseable output is
collapsed into a single ``verifier_error`` check rather than raising.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any, Optional

from core.schema import VerifierCheck

DEFAULT_TIMEOUT_S = 120


def _err(reason: str) -> tuple[bool, list[VerifierCheck]]:
    """Uniform failure result for any verifier malfunction."""
    return False, [VerifierCheck(name="verifier_error", passed=False, detail=reason)]


def _iter_json_candidates(text: str):
    """Yield decoded top-level JSON objects found anywhere in ``text``.

    Scans for balanced ``{...}`` spans (string/escape aware) and attempts to
    decode each. This tolerates log lines, tracebacks, or banners printed
    around the real JSON payload.
    """
    depth = 0
    start = -1
    in_str = False
    escaped = False
    for i, ch in enumerate(text):
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start != -1:
                    candidate = text[start : i + 1]
                    try:
                        yield json.loads(candidate)
                    except (ValueError, json.JSONDecodeError):
                        pass
                    start = -1


def _extract_result(stdout: str) -> Optional[dict[str, Any]]:
    """Pick the most plausible verifier JSON object from stdout.

    Prefers an object that has a ``checks`` key; among those, prefers the one
    with the most checks (ties broken by raw length — the "largest" object).
    Falls back to any decodable object that at least has a ``passed`` key, then
    to the largest decodable object.
    """
    objs = [o for o in _iter_json_candidates(stdout) if isinstance(o, dict)]
    if not objs:
        return None

    with_checks = [o for o in objs if isinstance(o.get("checks"), list)]
    if with_checks:
        return max(
            with_checks,
            key=lambda o: (len(o["checks"]), len(json.dumps(o, default=str))),
        )

    with_passed = [o for o in objs if "passed" in o]
    if with_passed:
        return max(with_passed, key=lambda o: len(json.dumps(o, default=str)))

    return max(objs, key=lambda o: len(json.dumps(o, default=str)))


def _coerce_checks(raw_checks: Any) -> list[VerifierCheck]:
    checks: list[VerifierCheck] = []
    if not isinstance(raw_checks, list):
        return checks
    for item in raw_checks:
        if not isinstance(item, dict):
            continue
        checks.append(
            VerifierCheck(
                name=str(item.get("name", "")),
                passed=bool(item.get("passed", False)),
                detail=str(item.get("detail", "")),
            )
        )
    return checks


def run_verifier(
    task_dir: str,
    workspace_dir: str,
    timeout_s: int = DEFAULT_TIMEOUT_S,
) -> tuple[bool, list[VerifierCheck]]:
    """Run ``<task_dir>/verify.py`` with CWD = ``workspace_dir``.

    Returns ``(overall_passed, [VerifierCheck, ...])``. On any error
    (missing verify.py, crash, timeout, unparseable output) returns
    ``(False, [VerifierCheck("verifier_error", False, <reason>)])`` and never
    raises.
    """
    verify_path = os.path.join(task_dir, "verify.py")
    if not os.path.isfile(verify_path):
        return _err(f"verify.py not found at {verify_path}")
    if not os.path.isdir(workspace_dir):
        return _err(f"workspace_dir not found: {workspace_dir}")

    try:
        proc = subprocess.run(
            [sys.executable, verify_path],
            cwd=workspace_dir,
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
    except subprocess.TimeoutExpired:
        return _err(f"verify.py timed out after {timeout_s}s")
    except Exception as exc:  # pragma: no cover - defensive
        return _err(f"failed to launch verify.py: {exc!r}")

    result = _extract_result(proc.stdout or "")
    if result is None:
        snippet = (proc.stderr or proc.stdout or "").strip()[:500]
        return _err(
            f"no JSON object in verify.py stdout (exit={proc.returncode}); "
            f"stderr/stdout: {snippet!r}"
        )

    checks = _coerce_checks(result.get("checks"))

    # Determine overall pass. Trust an explicit boolean "passed" in the JSON
    # if present; otherwise fall back to exit code == 0. Cross-check against
    # the parsed checks: if the JSON claims pass but a check failed, fail.
    if isinstance(result.get("passed"), bool):
        overall = result["passed"]
    else:
        overall = proc.returncode == 0

    if checks and overall and any(not c.passed for c in checks):
        overall = False

    return overall, checks
