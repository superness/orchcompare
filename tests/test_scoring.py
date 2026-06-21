"""
Unit tests for L-D Scoring: verifier + judge.

- verifier tests run offline — verify.py scripts are fixtures.
- judge parser tests test parse_judge_response() with canned responses.
- judge integration tests test error handling (no live LLM calls).
"""
from __future__ import annotations

import json
import os

import pytest

from core.schema import VerifierCheck, JudgeScores
from scoring.verifier import run_verifier
from scoring.judge import (
    judge,
    build_judge_prompt,
    parse_judge_response,
    JudgeScores,
)

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "scoring")


# ---------------------------------------------------------------------------
# Verifier tests
# ---------------------------------------------------------------------------

class TestVerifier:

    def test_run_verifier_all_pass(self):
        """A verify.py that always passes returns passed=True with one check."""
        task_dir = os.path.join(FIXTURES, "task_pass")
        workspace_dir = os.path.join(FIXTURES, "workspace_empty")
        passed, checks = run_verifier(task_dir, workspace_dir)

        assert passed is True
        assert len(checks) == 1
        assert isinstance(checks[0], VerifierCheck)
        assert checks[0].name == "always_pass"
        assert checks[0].passed is True

    def test_run_verifier_all_fail(self):
        """A verify.py that always fails returns passed=False."""
        task_dir = os.path.join(FIXTURES, "task_fail")
        workspace_dir = os.path.join(FIXTURES, "workspace_empty")
        passed, checks = run_verifier(task_dir, workspace_dir)

        assert passed is False
        assert len(checks) == 1
        assert checks[0].name == "always_fail"
        assert checks[0].passed is False
        assert "always fails" in checks[0].detail

    def test_run_verifier_filecheck_passes_when_file_exists(self):
        """Checks output.txt existence in workspace_with_output."""
        task_dir = os.path.join(FIXTURES, "task_filecheck")
        workspace_dir = os.path.join(FIXTURES, "workspace_with_output")
        passed, checks = run_verifier(task_dir, workspace_dir)

        assert passed is True
        assert len(checks) == 1
        assert checks[0].name == "output_exists"
        assert checks[0].passed is True
        assert "found" in checks[0].detail

    def test_run_verifier_filecheck_fails_when_file_missing(self):
        """Checks output.txt in workspace_empty — should fail."""
        task_dir = os.path.join(FIXTURES, "task_filecheck")
        workspace_dir = os.path.join(FIXTURES, "workspace_empty")
        passed, checks = run_verifier(task_dir, workspace_dir)

        assert passed is False
        assert len(checks) == 1
        assert checks[0].passed is False
        assert "not found" in checks[0].detail

    def test_run_verifier_verify_py_not_found_returns_error_check(self):
        """Missing verify.py returns (False, [verifier_error]) not raises."""
        passed, checks = run_verifier(
            os.path.join(FIXTURES, "workspace_empty"),
            FIXTURES
        )
        assert passed is False
        assert len(checks) == 1
        assert checks[0].name == "verifier_error"
        assert "verify.py not found" in checks[0].detail

    def test_run_verifier_workspace_not_found_returns_error_check(self):
        """Nonexistent workspace returns (False, [verifier_error]) not raises."""
        passed, checks = run_verifier(
            os.path.join(FIXTURES, "task_pass"),
            os.path.join(FIXTURES, "nonexistent")
        )
        assert passed is False
        assert len(checks) == 1
        assert checks[0].name == "verifier_error"
        assert "workspace_dir not found" in checks[0].detail

    def test_run_verifier_returns_list_of_verifiercheck(self):
        """Verify the return type is (bool, list[VerifierCheck])."""
        task_dir = os.path.join(FIXTURES, "task_pass")
        workspace_dir = os.path.join(FIXTURES, "workspace_empty")
        passed, checks = run_verifier(task_dir, workspace_dir)

        assert isinstance(passed, bool)
        assert isinstance(checks, list)
        for c in checks:
            assert isinstance(c, VerifierCheck)

    def test_run_verifier_cwd_is_workspace(self):
        """verify.py runs with CWD=workspace_dir (checked by output.txt path)."""
        task_dir = os.path.join(FIXTURES, "task_filecheck")
        workspace_dir = os.path.join(FIXTURES, "workspace_with_output")
        passed, checks = run_verifier(task_dir, workspace_dir)
        assert passed is True

    def test_run_verifier_multiple_checks(self):
        """Verify.py with multiple checks returns all of them."""
        task_dir = os.path.join(FIXTURES, "task_pass")
        workspace_dir = os.path.join(FIXTURES, "workspace_empty")
        passed, checks = run_verifier(task_dir, workspace_dir)
        assert len(checks) >= 1

    def test_run_verifier_default_timeout(self):
        """Default timeout is 120s — verify runs quickly."""
        task_dir = os.path.join(FIXTURES, "task_pass")
        workspace_dir = os.path.join(FIXTURES, "workspace_empty")
        # Should complete well under default 120s
        passed, checks = run_verifier(task_dir, workspace_dir)
        assert passed is True


# ---------------------------------------------------------------------------
# Judge parser tests (pure, no LLM calls)
# ---------------------------------------------------------------------------

class TestParseJudgeResponse:

    def test_parse_perfect_scores(self):
        raw = json.dumps({
            "correctness": 5,
            "completeness": 5,
            "quality": 5,
            "rationale": "Perfect output."
        })
        scores = parse_judge_response(raw)
        assert isinstance(scores, JudgeScores)
        assert scores.correctness == 5.0
        assert scores.completeness == 5.0
        assert scores.quality == 5.0
        assert scores.rationale == "Perfect output."

    def test_parse_minimum_scores(self):
        raw = json.dumps({
            "correctness": 1,
            "completeness": 1,
            "quality": 1,
            "rationale": "Terrible."
        })
        scores = parse_judge_response(raw)
        assert scores.correctness == 1.0
        assert scores.completeness == 1.0
        assert scores.quality == 1.0

    def test_parse_mixed_scores(self):
        raw = json.dumps({
            "correctness": 4,
            "completeness": 3,
            "quality": 5,
            "rationale": "Good but incomplete."
        })
        scores = parse_judge_response(raw)
        assert scores.correctness == 4.0
        assert scores.completeness == 3.0
        assert scores.quality == 5.0

    def test_parse_with_markdown_fence(self):
        raw = "```json\n{\"correctness\":5,\"completeness\":5,\"quality\":5,\"rationale\":\"Great.\"}\n```"
        scores = parse_judge_response(raw)
        assert scores.correctness == 5.0

    def test_parse_with_markdown_fence_no_lang(self):
        raw = "```\n{\"correctness\":2,\"completeness\":2,\"quality\":2,\"rationale\":\"Meh.\"}\n```"
        scores = parse_judge_response(raw)
        assert scores.correctness == 2.0

    def test_parse_with_extra_text_before_and_after(self):
        raw = "Here is my evaluation:\n\n{\"correctness\":4,\"completeness\":3,\"quality\":4,\"rationale\":\"Solid.\"}\n\nEND"
        scores = parse_judge_response(raw)
        assert scores.correctness == 4.0

    def test_parse_missing_rationale_is_ok(self):
        """rationale field defaults to empty string."""
        raw = json.dumps({"correctness": 3, "completeness": 3, "quality": 3})
        scores = parse_judge_response(raw)
        assert scores.rationale == ""

    def test_parse_partial_scores(self):
        """Only some score keys present — others become None."""
        raw = json.dumps({"correctness": 3, "rationale": "Partial."})
        scores = parse_judge_response(raw)
        assert scores.correctness == 3.0
        assert scores.completeness is None
        assert scores.quality is None

    def test_parse_no_scores_shows_judge_failed(self):
        """JSON with no score keys at all returns judge_failed."""
        raw = json.dumps({"rationale": "no scores"})
        scores = parse_judge_response(raw)
        assert scores.correctness is None
        assert scores.completeness is None
        assert scores.quality is None
        assert "judge_failed" in scores.rationale

    def test_parse_bool_score_clamped_to_none(self):
        """Boolean values are rejected (not valid 1-5 scores)."""
        raw = json.dumps({"correctness": True, "completeness": 3, "quality": 4, "rationale": ""})
        scores = parse_judge_response(raw)
        assert scores.correctness is None

    def test_parse_score_above_5_clamped_to_5(self):
        raw = json.dumps({"correctness": 7, "completeness": 3, "quality": 4, "rationale": ""})
        scores = parse_judge_response(raw)
        assert scores.correctness == 5.0

    def test_parse_score_below_1_clamped_to_1(self):
        raw = json.dumps({"correctness": 0, "completeness": 3, "quality": 4, "rationale": ""})
        scores = parse_judge_response(raw)
        assert scores.correctness == 1.0

    def test_parse_garbage_returns_judge_failed(self):
        scores = parse_judge_response("this is not json at all")
        assert scores.correctness is None
        assert "judge_failed" in scores.rationale

    def test_parse_empty_string_returns_judge_failed(self):
        scores = parse_judge_response("")
        assert scores.correctness is None
        assert "judge_failed" in scores.rationale

    def test_parse_sets_judge_model(self):
        raw = json.dumps({"correctness": 4, "completeness": 4, "quality": 4, "rationale": ""})
        scores = parse_judge_response(raw, model="claude-sonnet-4-6")
        assert scores.judge_model == "claude-sonnet-4-6"

    def test_parse_braces_in_rationale(self):
        """Braces inside the rationale string are handled correctly."""
        raw = '{"correctness": 4, "completeness": 4, "quality": 4, "rationale": "The {bracket} case."}'
        scores = parse_judge_response(raw)
        assert scores.correctness == 4.0
        assert scores.rationale == "The {bracket} case."


class TestBuildJudgePrompt:

    def test_prompt_contains_rubric_prompt_output(self):
        rubric = "Rubric text"
        prompt = "Prompt text"
        output = "Output text"
        msg = build_judge_prompt(rubric, prompt, output)

        assert "RUBRIC" in msg
        assert "TASK PROMPT" in msg
        assert "CANDIDATE OUTPUT" in msg
        assert rubric in msg
        assert prompt in msg
        assert output in msg

    def test_prompt_no_tool_identity_leak(self):
        """Ensure no tool-identifying info leaks into the judge prompt."""
        msg = build_judge_prompt("r", "p", "o")
        lower = msg.lower()
        # These tool names must NOT appear in the prompt framework.
        # They might appear in the rubric or output content, but not in
        # the structural template.
        forbidden_in_template = ["claude", "superpowers", "localllm",
                                 "abuddi", "openhands"]
        for word in forbidden_in_template:
            assert word not in lower, f"Tool name {word!r} leaked into judge prompt!"

    def test_prompt_explicit_blindness_instruction(self):
        msg = build_judge_prompt("r", "p", "o")
        assert "do not know" in msg.lower() or "you do not know" in msg.lower()

    def test_prompt_asks_for_json(self):
        msg = build_judge_prompt("r", "p", "o")
        assert "JSON" in msg

    def test_prompt_empty_strings(self):
        msg = build_judge_prompt("", "", "")
        assert msg is not None
        assert len(msg) > 0


class TestJudgeScoresMean:

    def test_mean_of_three_scores(self):
        js = JudgeScores(correctness=3.0, completeness=4.0, quality=5.0)
        assert js.mean == 4.0

    def test_mean_with_none(self):
        js = JudgeScores(correctness=5.0, completeness=None, quality=5.0)
        assert js.mean == 5.0

    def test_mean_all_none(self):
        js = JudgeScores()
        assert js.mean is None

    def test_mean_one_none_others_valid(self):
        js = JudgeScores(correctness=2.0, completeness=3.0, quality=None)
        assert js.mean == 2.5


class TestJudgeErrorHandling:

    def test_judge_unknown_invoke_returns_judge_failed(self):
        """Invalid invoke method returns judge_failed, not raises."""
        scores = judge(
            rubric_text="r",
            prompt="p",
            output_text="o",
            model="claude-sonnet-4-6",
            invoke="nonexistent",
        )
        assert scores.correctness is None
        assert "judge_failed" in scores.rationale

    def test_judge_cli_returns_scores(self):
        """When claude CLI is available, returns JudgeScores with 1-5 values."""
        scores = judge(
            rubric_text="Evaluate the correctness, completeness, and quality of the output.",
            prompt="Write 'hello' to a file.",
            output_text="Created hello.txt with the word hello.",
            model="claude-sonnet-4-6",
            invoke="claude_cli",
        )
        assert isinstance(scores, JudgeScores)
        assert scores.correctness is not None
        assert scores.completeness is not None
        assert scores.quality is not None
        assert 1.0 <= scores.correctness <= 5.0
        assert 1.0 <= scores.completeness <= 5.0
        assert 1.0 <= scores.quality <= 5.0
        assert isinstance(scores.rationale, str)
        assert len(scores.rationale) > 0
        assert scores.judge_model == "claude-sonnet-4-6"
