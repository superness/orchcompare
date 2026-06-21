#!/usr/bin/env python3
"""Verifier for the fizzbuzz task. CWD = finished workspace."""
import importlib.util
import json
import os
import sys


def load_fizzbuzz():
    path = os.path.join(os.getcwd(), "fizzbuzz.py")
    if not os.path.isfile(path):
        return None, "fizzbuzz.py not found in CWD"
    spec = importlib.util.spec_from_file_location("fizzbuzz_mod", path)
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except Exception as e:  # noqa: BLE001
        return None, f"import failed: {e!r}"
    fn = getattr(mod, "fizzbuzz", None)
    if not callable(fn):
        return None, "fizzbuzz is not callable / missing"
    return fn, ""


def main():
    checks = []
    fn, err = load_fizzbuzz()
    checks.append({
        "name": "fizzbuzz.py importable with fizzbuzz()",
        "passed": fn is not None,
        "detail": err or "ok",
    })

    if fn is not None:
        # n = 15 expected
        expected15 = []
        for i in range(1, 16):
            if i % 15 == 0:
                expected15.append("FizzBuzz")
            elif i % 3 == 0:
                expected15.append("Fizz")
            elif i % 5 == 0:
                expected15.append("Buzz")
            else:
                expected15.append(i)
        try:
            got15 = fn(15)
        except Exception as e:  # noqa: BLE001
            got15 = None
            checks.append({"name": "fizzbuzz(15) runs", "passed": False,
                           "detail": f"raised {e!r}"})
        else:
            checks.append({"name": "fizzbuzz(15) runs", "passed": True,
                           "detail": "ok"})
            checks.append({
                "name": "fizzbuzz(15) correct values",
                "passed": got15 == expected15,
                "detail": f"got {got15!r}",
            })
            # type check: non-special entries must be ints
            type_ok = isinstance(got15, list) and isinstance(got15[0], int) \
                and isinstance(got15[1], int)
            checks.append({
                "name": "non-special entries are ints",
                "passed": bool(type_ok),
                "detail": f"got15[0]={got15[0]!r} got15[1]={got15[1]!r}"
                if isinstance(got15, list) and len(got15) >= 2 else "bad list",
            })

        # empty / edge
        try:
            empty = fn(0)
            edge_ok = empty == []
        except Exception as e:  # noqa: BLE001
            edge_ok = False
            empty = f"raised {e!r}"
        checks.append({
            "name": "fizzbuzz(0) == []",
            "passed": bool(edge_ok),
            "detail": f"got {empty!r}",
        })

    passed = all(c["passed"] for c in checks)
    print(json.dumps({"checks": checks, "passed": passed}))
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
