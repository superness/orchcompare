"""L-D Scoring: LLM-as-judge.

``judge()`` scores a candidate output against a task rubric on three 1-5 axes
(correctness, completeness, quality) plus a free-text rationale. The judging
prompt is **blind to tool identity**: it never names or hints at which
orchestrator produced the candidate output, so no tool can be favored by the
judge. The output is presented only as an anonymous "CANDIDATE OUTPUT" block.

Two invocation paths:

  * ``invoke="claude_cli"`` (default) — shells out to ``claude -p <prompt>``
    and parses the JSON from stdout.
  * ``invoke="anthropic_api"`` — uses the ``anthropic`` SDK with
    ``ANTHROPIC_API_KEY`` (import guarded).

JSON extraction is factored into ``parse_judge_response`` so the parser can be
unit-tested without calling an LLM. ``judge()`` never raises — on any failure
it returns a ``JudgeScores`` with ``None`` scores and a ``judge_failed: ...``
rationale.
"""
from __future__ import annotations

import json
import subprocess
from typing import Any, Optional

from core.schema import JudgeScores

DEFAULT_MODEL = "claude-sonnet-4-6"
DEFAULT_TIMEOUT_S = 180

_SCORE_KEYS = ("correctness", "completeness", "quality")


def build_judge_prompt(rubric_text: str, prompt: str, output_text: str) -> str:
    """Construct the blind judging prompt.

    Blindness is enforced structurally: only the task prompt, the rubric, and
    the candidate output are presented. The candidate is labelled neutrally
    ("CANDIDATE OUTPUT") with no mention of which tool/agent/model produced it,
    so the judge cannot condition its scores on tool identity. An explicit
    instruction also tells the judge that the producer is unknown and must not
    matter.
    """
    return f"""You are a strict, impartial evaluator. You will score a CANDIDATE \
OUTPUT that was produced by some system in response to a TASK PROMPT, judged \
against a RUBRIC.

You do not know which system produced the candidate output, and it must not \
matter. Judge ONLY the content of the candidate output on its own merits \
against the rubric. Do not speculate about, infer, or reward any particular \
tool, model, vendor, or author.

Score on three axes, each an INTEGER from 1 (worst) to 5 (best):
  - correctness:  Is the output factually/technically correct and free of errors?
  - completeness: Does it fully satisfy everything the task and rubric ask for?
  - quality:      Is it clear, well-structured, and well-executed?

== TASK PROMPT ==
{prompt}

== RUBRIC ==
{rubric_text}

== CANDIDATE OUTPUT ==
{output_text}

== INSTRUCTIONS ==
Respond with a SINGLE JSON object and nothing else. No markdown, no code \
fences, no prose before or after. Use exactly this shape:
{{"correctness": <1-5>, "completeness": <1-5>, "quality": <1-5>, "rationale": "<one concise paragraph>"}}
"""


def _clamp_score(value: Any) -> Optional[float]:
    """Coerce a value to a float in [1, 5], or None if not a usable number."""
    if isinstance(value, bool):  # bool is an int subclass — reject it
        return None
    if not isinstance(value, (int, float)):
        try:
            value = float(value)
        except (TypeError, ValueError):
            return None
    value = float(value)
    if value < 1.0:
        value = 1.0
    elif value > 5.0:
        value = 5.0
    return value


def _strip_fences(text: str) -> str:
    """Remove a wrapping ```...``` / ```json ... ``` markdown fence if present."""
    s = text.strip()
    if s.startswith("```"):
        first_nl = s.find("\n")
        if first_nl != -1:
            s = s[first_nl + 1 :]
        if s.rstrip().endswith("```"):
            s = s.rstrip()[:-3]
    return s.strip()


def _iter_json_objects(text: str):
    """Yield decoded top-level JSON objects found anywhere in ``text``.

    String/escape-aware brace matching so braces inside the rationale string
    don't break extraction.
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


def parse_judge_response(raw: str, model: str = "") -> JudgeScores:
    """Extract scores from a (possibly messy) LLM response string.

    Tolerates markdown fences, prose surrounding the JSON, and braces inside
    the rationale. Prefers the object carrying the most score keys. Always
    returns a ``JudgeScores``; on failure the scores are ``None`` and the
    rationale begins with ``judge_failed:``. This is the pure, LLM-free core
    used by the unit tests.
    """
    if not raw or not raw.strip():
        return JudgeScores(rationale="judge_failed: empty judge response", judge_model=model)

    # 1) Try the whole thing (after stripping a markdown fence) as one object.
    candidates: list[dict] = []
    stripped = _strip_fences(raw)
    try:
        obj = json.loads(stripped)
        if isinstance(obj, dict):
            candidates.append(obj)
    except (ValueError, json.JSONDecodeError):
        pass

    # 2) Otherwise scan for embedded JSON objects.
    if not candidates:
        candidates = [o for o in _iter_json_objects(raw) if isinstance(o, dict)]

    if not candidates:
        return JudgeScores(
            rationale=f"judge_failed: no JSON object found in response: {raw[:300]!r}",
            judge_model=model,
        )

    def score_count(o: dict) -> int:
        return sum(1 for k in _SCORE_KEYS if k in o)

    best = max(candidates, key=lambda o: (score_count(o), len(json.dumps(o, default=str))))

    correctness = _clamp_score(best.get("correctness"))
    completeness = _clamp_score(best.get("completeness"))
    quality = _clamp_score(best.get("quality"))
    rationale = best.get("rationale", "")
    if not isinstance(rationale, str):
        rationale = json.dumps(rationale, default=str)

    if correctness is None and completeness is None and quality is None:
        return JudgeScores(
            rationale=f"judge_failed: no usable scores in JSON: {best!r}",
            judge_model=model,
        )

    return JudgeScores(
        correctness=correctness,
        completeness=completeness,
        quality=quality,
        rationale=rationale,
        judge_model=model,
    )


def _invoke_claude_cli(prompt: str, model: str, timeout_s: int) -> str:
    """Call ``claude -p <prompt>`` and return stdout. Raises on failure."""
    cmd = ["claude", "-p", prompt, "--model", model]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout_s,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"claude CLI exited {proc.returncode}: {(proc.stderr or '').strip()[:300]}"
        )
    return proc.stdout or ""


def _invoke_anthropic_api(prompt: str, model: str) -> str:
    """Call the Anthropic Messages API via the SDK. Raises on failure."""
    try:
        import anthropic  # guarded import
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise RuntimeError(f"anthropic SDK not installed: {exc}") from exc

    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY from env
    message = client.messages.create(
        model=model,
        max_tokens=1024,
        messages=[{"role": "user", "content": prompt}],
    )
    parts = [b.text for b in message.content if getattr(b, "type", None) == "text"]
    return "".join(parts)


def judge(
    rubric_text: str,
    prompt: str,
    output_text: str,
    model: str = DEFAULT_MODEL,
    invoke: str = "claude_cli",
    timeout_s: int = DEFAULT_TIMEOUT_S,
) -> JudgeScores:
    """Score ``output_text`` against ``rubric_text`` for ``prompt``.

    The judging prompt is blind to which tool produced ``output_text``.
    ``invoke`` selects the backend: ``"claude_cli"`` (default) or
    ``"anthropic_api"``. Never raises — returns ``JudgeScores`` with ``None``
    scores and a ``judge_failed: ...`` rationale on any error. ``judge_model``
    is always set on the result.
    """
    judge_prompt = build_judge_prompt(rubric_text, prompt, output_text)

    try:
        if invoke == "claude_cli":
            raw = _invoke_claude_cli(judge_prompt, model, timeout_s)
        elif invoke == "anthropic_api":
            raw = _invoke_anthropic_api(judge_prompt, model)
        else:
            return JudgeScores(
                rationale=f"judge_failed: unknown invoke mode {invoke!r}",
                judge_model=model,
            )
    except subprocess.TimeoutExpired:
        return JudgeScores(
            rationale=f"judge_failed: judge timed out after {timeout_s}s",
            judge_model=model,
        )
    except Exception as exc:
        return JudgeScores(
            rationale=f"judge_failed: {exc!r}",
            judge_model=model,
        )

    return parse_judge_response(raw, model=model)
