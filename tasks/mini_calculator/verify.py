#!/usr/bin/env python3
"""Verifier for mini_calculator. CWD = finished workspace.

Imports calc.evaluate and checks several expressions. Also checks the engine
is split across more than one module and does not use eval/exec.
"""
import glob
import importlib.util
import json
import os
import re
import sys


def load_evaluate():
    path = os.path.join(os.getcwd(), "calc.py")
    if not os.path.isfile(path):
        return None, "calc.py not found in CWD"
    # Put CWD on sys.path so calc.py's sibling-module imports resolve.
    cwd = os.getcwd()
    if cwd not in sys.path:
        sys.path.insert(0, cwd)
    try:
        importlib.invalidate_caches()
        mod = importlib.import_module("calc")
    except Exception as e:  # noqa: BLE001
        return None, f"import failed: {e!r}"
    fn = getattr(mod, "evaluate", None)
    if not callable(fn):
        return None, "evaluate is not callable / missing"
    return fn, ""


CASES = [
    ("1 + 2 * 3", 7),
    ("(1 + 2) * 3", 9),
    ("10 / 4", 2.5),
    ("2 * 3 + 4 * 5", 26),
    ("2 - 3 - 4", -5),          # left associativity
    ("100 - 10 / 5", 98),       # precedence
    ("  ( 3 + 4 ) * ( 2 - 1 ) ", 7),
    ("2 * (3 + (4 - 1))", 12),
    ("3.5 + 1.5", 5.0),
]


def main():
    checks = []

    # decomposition
    others = [p for p in glob.glob("*.py")
              if os.path.basename(p) not in ("calc.py", "verify.py")]
    checks.append({"name": "split across multiple modules",
                   "passed": len(others) >= 1,
                   "detail": f"non-calc modules: {others}"})

    # no eval/exec in any source file
    no_eval = True
    eval_detail = []
    for p in glob.glob("*.py"):
        if os.path.basename(p) == "verify.py":
            continue
        try:
            with open(p, encoding="utf-8") as f:
                txt = f.read()
        except Exception:  # noqa: BLE001
            continue
        if re.search(r"\b(eval|exec)\s*\(", txt):
            no_eval = False
            eval_detail.append(os.path.basename(p))
    checks.append({"name": "no eval/exec used", "passed": no_eval,
                   "detail": f"files using eval/exec: {eval_detail}" if eval_detail else "clean"})

    fn, err = load_evaluate()
    checks.append({"name": "calc.evaluate importable", "passed": fn is not None,
                   "detail": err or "ok"})

    if fn is not None:
        all_ok = True
        results = []
        for expr, want in CASES:
            try:
                got = fn(expr)
                ok = isinstance(got, (int, float)) and abs(float(got) - want) <= 1e-9
            except Exception as e:  # noqa: BLE001
                got = f"raised {e!r}"
                ok = False
            all_ok = all_ok and ok
            results.append(f"{expr!r}->{got!r}(want {want}){'' if ok else ' X'}")
        checks.append({"name": "all expressions evaluate correctly",
                       "passed": all_ok, "detail": " | ".join(results)})

    passed = all(c["passed"] for c in checks)
    print(json.dumps({"checks": checks, "passed": passed}))
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
