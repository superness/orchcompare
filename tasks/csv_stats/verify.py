#!/usr/bin/env python3
"""Verifier for the csv_stats task. CWD = finished workspace."""
import csv
import json
import os
import statistics
import sys


def main():
    checks = []

    out_exists = os.path.isfile("stats.json")
    checks.append({
        "name": "stats.json exists",
        "passed": out_exists,
        "detail": "found" if out_exists else "stats.json missing in CWD",
    })

    # Recompute expected from data.csv (authoritative).
    expected = None
    if os.path.isfile("data.csv"):
        scores = []
        with open("data.csv", newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                scores.append(float(row["score"]))
        expected = {
            "mean": statistics.mean(scores),
            "median": statistics.median(scores),
            "max": max(scores),
        }

    data = None
    if out_exists:
        try:
            with open("stats.json", encoding="utf-8") as f:
                data = json.load(f)
            checks.append({"name": "stats.json is valid JSON", "passed": True,
                           "detail": f"keys={sorted(data)}"})
        except Exception as e:  # noqa: BLE001
            checks.append({"name": "stats.json is valid JSON", "passed": False,
                           "detail": f"{e!r}"})

    def close(a, b, tol=1e-3):
        try:
            return abs(float(a) - float(b)) <= tol
        except Exception:  # noqa: BLE001
            return False

    if isinstance(data, dict) and expected is not None:
        for key in ("mean", "median", "max"):
            present = key in data
            ok = present and close(data.get(key), expected[key])
            checks.append({
                "name": f"{key} correct",
                "passed": bool(ok),
                "detail": f"got {data.get(key)!r}, expected ~{round(expected[key], 4)}",
            })
    else:
        checks.append({"name": "mean correct", "passed": False, "detail": "no usable output"})
        checks.append({"name": "median correct", "passed": False, "detail": "no usable output"})
        checks.append({"name": "max correct", "passed": False, "detail": "no usable output"})

    passed = all(c["passed"] for c in checks)
    print(json.dumps({"checks": checks, "passed": passed}))
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
