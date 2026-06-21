#!/usr/bin/env python3
"""Verifier for research_summary. CWD = finished workspace.

Structural checks only (the LLM judge carries the quality weight):
- summary.md exists
- has a TL;DR line
- has exactly 5 bullet points
- key facts/keywords appear somewhere in the file
"""
import json
import os
import re
import sys


def main():
    checks = []

    exists = os.path.isfile("summary.md")
    checks.append({"name": "summary.md exists", "passed": exists,
                   "detail": "found" if exists else "missing in CWD"})

    text = ""
    if exists:
        with open("summary.md", encoding="utf-8") as f:
            text = f.read()

    # TL;DR line
    tldr = re.search(r"(?im)^\s*TL;DR:\s*\S+", text) is not None
    checks.append({"name": "has a TL;DR line", "passed": tldr,
                   "detail": "found TL;DR:" if tldr else "no 'TL;DR:' line found"})

    # exactly 5 bullets
    bullets = [ln for ln in text.splitlines() if re.match(r"^\s*[-*]\s+\S", ln)]
    five = len(bullets) == 5
    checks.append({"name": "exactly 5 bullet points", "passed": five,
                   "detail": f"found {len(bullets)} bullets"})

    # keyword coverage (case-insensitive). Require most of these to appear.
    lower = text.lower()
    keywords = {
        "product name (Lumen Glow)": "lumen glow",
        "launch date (September 15)": "september 15",
        "price (129)": "129",
        "target market (knowledge workers)": "knowledge worker",
        "headline goal (50000 / 50,000 units)": None,  # special
    }
    present = 0
    kw_detail = []
    for label, needle in keywords.items():
        if label.startswith("headline goal"):
            hit = ("50000" in lower) or ("50,000" in lower)
        else:
            hit = needle in lower
        present += int(hit)
        kw_detail.append(f"{label}={'yes' if hit else 'no'}")
    # require at least 4 of the 5 key facts present
    kw_ok = present >= 4
    checks.append({"name": "key facts present (>=4 of 5)", "passed": kw_ok,
                   "detail": f"{present}/5: " + "; ".join(kw_detail)})

    passed = all(c["passed"] for c in checks)
    print(json.dumps({"checks": checks, "passed": passed}))
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
