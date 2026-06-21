#!/usr/bin/env python3
"""Verifier for multifile_todo. CWD = finished workspace.

Drives `python cli.py ...` via subprocess and checks behaviour + persistence
+ that the app is decomposed into more than one module.
"""
import glob
import json
import os
import re
import subprocess
import sys


def run_cli(*args, timeout=40):
    proc = subprocess.run(
        [sys.executable, "cli.py", *args],
        capture_output=True, text=True, timeout=timeout, cwd=os.getcwd(),
    )
    return proc


def main():
    checks = []

    has_cli = os.path.isfile("cli.py")
    checks.append({"name": "cli.py present", "passed": has_cli,
                   "detail": "found" if has_cli else "missing"})

    # decomposition: at least one other .py module besides cli.py and verify.py
    others = [p for p in glob.glob("*.py")
              if os.path.basename(p) not in ("cli.py", "verify.py")]
    checks.append({"name": "separate storage module present",
                   "passed": len(others) >= 1,
                   "detail": f"other .py modules: {others}"})

    if not has_cli:
        print(json.dumps({"checks": checks, "passed": False}))
        sys.exit(1)

    # Start from a clean slate.
    if os.path.isfile("todos.json"):
        try:
            os.remove("todos.json")
        except OSError:
            pass

    # add two tasks
    add_ok = True
    add_detail = []
    for text in ("buy milk", "walk dog"):
        try:
            p = run_cli("add", text)
            add_ok = add_ok and p.returncode == 0
            add_detail.append(f"add {text!r}: exit={p.returncode}")
        except Exception as e:  # noqa: BLE001
            add_ok = False
            add_detail.append(f"add {text!r}: raised {e!r}")
    checks.append({"name": "add command works", "passed": add_ok,
                   "detail": "; ".join(add_detail)})

    # list shows both open
    list_ok = False
    list_detail = "did not run"
    try:
        p = run_cli("list")
        out = p.stdout
        # expect two lines containing the texts and an open marker [ ]
        has_milk = re.search(r"1\.\s*\[\s\]\s*buy milk", out) is not None
        has_dog = re.search(r"2\.\s*\[\s\]\s*walk dog", out) is not None
        list_ok = p.returncode == 0 and has_milk and has_dog
        list_detail = f"exit={p.returncode}; out={out!r}"
    except Exception as e:  # noqa: BLE001
        list_detail = f"raised {e!r}"
    checks.append({"name": "list shows added open tasks", "passed": list_ok,
                   "detail": list_detail})

    # persistence: todos.json exists and has 2 entries
    persist_ok = False
    persist_detail = "todos.json missing"
    if os.path.isfile("todos.json"):
        try:
            with open("todos.json", encoding="utf-8") as f:
                data = json.load(f)
            # accept either a list or a dict containing a list
            items = data if isinstance(data, list) else (
                data.get("todos") or data.get("tasks") or data.get("items"))
            persist_ok = isinstance(items, list) and len(items) == 2
            persist_detail = f"todos.json items={items!r}"
        except Exception as e:  # noqa: BLE001
            persist_detail = f"read failed {e!r}"
    checks.append({"name": "tasks persist to todos.json (2 items)",
                   "passed": persist_ok, "detail": persist_detail})

    # done 1 -> then list shows [x] for task 1, [ ] for task 2
    done_ok = False
    done_detail = "did not run"
    try:
        pd = run_cli("done", "1")
        pl = run_cli("list")
        out = pl.stdout
        marked = re.search(r"1\.\s*\[x\]\s*buy milk", out) is not None
        still_open = re.search(r"2\.\s*\[\s\]\s*walk dog", out) is not None
        done_ok = pd.returncode == 0 and marked and still_open
        done_detail = f"done exit={pd.returncode}; list out={out!r}"
    except Exception as e:  # noqa: BLE001
        done_detail = f"raised {e!r}"
    checks.append({"name": "done marks task as completed", "passed": done_ok,
                   "detail": done_detail})

    passed = all(c["passed"] for c in checks)
    print(json.dumps({"checks": checks, "passed": passed}))
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
