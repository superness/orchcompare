#!/usr/bin/env python3
"""Verifier for refactor_dedup. CWD = finished workspace.

1. The existing test suite must still pass.
2. A duplication heuristic: the repeated tax/round block must no longer be
   copy-pasted across the public functions.
"""
import json
import os
import re
import subprocess
import sys


def main():
    checks = []

    for fname in ("pricing.py", "test_pricing.py"):
        ex = os.path.isfile(fname)
        checks.append({"name": f"{fname} present", "passed": ex,
                       "detail": "found" if ex else "missing"})

    # 1. tests still pass
    tests_ok = False
    detail = "did not run"
    if all(os.path.isfile(f) for f in ("pricing.py", "test_pricing.py")):
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "unittest", "-v", "test_pricing"],
                capture_output=True, text=True, timeout=60, cwd=os.getcwd(),
            )
            tests_ok = proc.returncode == 0
            combined = (proc.stdout + proc.stderr).strip()
            detail = f"exit={proc.returncode}; tail={combined[-300:]!r}"
        except Exception as e:  # noqa: BLE001
            detail = f"runner raised {e!r}"
    checks.append({"name": "test_pricing suite passes", "passed": tests_ok,
                   "detail": detail})

    # 2. duplication heuristic
    src = ""
    try:
        with open("pricing.py", encoding="utf-8") as f:
            src = f.read()
    except Exception as e:  # noqa: BLE001
        src = ""
        checks.append({"name": "pricing.py readable", "passed": False, "detail": f"{e!r}"})

    # Public functions still present
    funcs = re.findall(r"^def (\w+)\(", src, re.MULTILINE)
    have_public = all(n in funcs for n in ("price_regular", "price_member", "price_vip"))
    checks.append({"name": "public functions preserved", "passed": have_public,
                   "detail": f"defs found: {funcs}"})

    # Heuristic A: the tax+round computation block should not be repeated 3x.
    # Count occurrences of the characteristic rounding expression.
    round_hits = len(re.findall(r"round\(", src))
    tax_hits = len(re.findall(r"TAX_RATE", src))
    # In a deduped version the round() and tax math live in one helper, so
    # we expect at most 2 round() calls and at most 2 TAX_RATE uses
    # (1 helper use + the module constant definition counts as a use too).
    dedup_round_ok = round_hits <= 2
    checks.append({"name": "rounding not copy-pasted (<=2 round() calls)",
                   "passed": dedup_round_ok,
                   "detail": f"round() appears {round_hits} times"})

    # Heuristic B: there should be a helper beyond the 3 public functions,
    # OR the public functions should each be short (delegating). Require a
    # 4th def (a helper) OR every public function body <= 3 statements.
    helper_present = len([f for f in funcs
                          if f not in ("price_regular", "price_member", "price_vip")]) >= 1
    checks.append({"name": "shared helper introduced", "passed": helper_present,
                   "detail": f"non-public defs: "
                   f"{[f for f in funcs if f not in ('price_regular','price_member','price_vip')]}"})

    passed = all(c["passed"] for c in checks)
    print(json.dumps({"checks": checks, "passed": passed}))
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
