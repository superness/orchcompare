#!/usr/bin/env python3
"""Verifier for the smoke task. CWD = finished workspace."""
import json
import os
import subprocess
import sys


def main():
    checks = []

    exists = os.path.isfile("hello.py")
    checks.append({
        "name": "hello.py exists",
        "passed": exists,
        "detail": "found hello.py" if exists else "hello.py not found in CWD",
    })

    stdout = ""
    ran_ok = False
    if exists:
        try:
            proc = subprocess.run(
                [sys.executable, "hello.py"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            stdout = proc.stdout
            ran_ok = proc.returncode == 0
        except Exception as e:  # noqa: BLE001
            stdout = ""
            ran_ok = False
            checks.append({
                "name": "hello.py runs",
                "passed": False,
                "detail": f"execution raised: {e!r}",
            })
        else:
            checks.append({
                "name": "hello.py runs",
                "passed": ran_ok,
                "detail": f"exit code {proc.returncode}",
            })

    token_ok = stdout.strip() == "ORCHCOMPARE_OK"
    checks.append({
        "name": "prints ORCHCOMPARE_OK",
        "passed": token_ok,
        "detail": f"stdout stripped = {stdout.strip()!r}",
    })

    passed = all(c["passed"] for c in checks)
    print(json.dumps({"checks": checks, "passed": passed}))
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
