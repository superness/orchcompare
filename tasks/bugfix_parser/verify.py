#!/usr/bin/env python3
"""Verifier for the bugfix_parser task. CWD = finished workspace.

Runs the existing unittest suite in a subprocess and checks it passes.
"""
import json
import os
import subprocess
import sys


def main():
    checks = []

    for fname in ("parser.py", "test_parser.py"):
        ex = os.path.isfile(fname)
        checks.append({"name": f"{fname} present", "passed": ex,
                       "detail": "found" if ex else "missing"})

    tests_ok = False
    detail = "did not run"
    if all(os.path.isfile(f) for f in ("parser.py", "test_parser.py")):
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "unittest", "-v", "test_parser"],
                capture_output=True, text=True, timeout=60, cwd=os.getcwd(),
            )
            tests_ok = proc.returncode == 0
            combined = (proc.stdout + proc.stderr).strip()
            detail = f"exit={proc.returncode}; tail={combined[-300:]!r}"
        except Exception as e:  # noqa: BLE001
            tests_ok = False
            detail = f"runner raised {e!r}"

    checks.append({"name": "unittest suite passes", "passed": tests_ok,
                   "detail": detail})

    # Guard: ensure the test file was not gutted (keep all 6 test methods).
    test_count_ok = False
    try:
        with open("test_parser.py", encoding="utf-8") as f:
            body = f.read()
        n = body.count("def test_")
        test_count_ok = n >= 6
        checks.append({"name": "test suite intact (>=6 tests)",
                       "passed": test_count_ok, "detail": f"found {n} test methods"})
    except Exception as e:  # noqa: BLE001
        checks.append({"name": "test suite intact (>=6 tests)", "passed": False,
                       "detail": f"{e!r}"})

    passed = all(c["passed"] for c in checks)
    print(json.dumps({"checks": checks, "passed": passed}))
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
