#!/usr/bin/env python3
"""Verifier for the json_api_client task. CWD = finished workspace."""
import importlib.util
import json
import os
import sys
from collections import defaultdict


def load_aggregate():
    path = os.path.join(os.getcwd(), "client.py")
    if not os.path.isfile(path):
        return None, "client.py not found in CWD"
    spec = importlib.util.spec_from_file_location("client_mod", path)
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except Exception as e:  # noqa: BLE001
        return None, f"import failed: {e!r}"
    fn = getattr(mod, "aggregate", None)
    if not callable(fn):
        return None, "aggregate is not callable / missing"
    return fn, ""


def expected_from(path):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    orders = data["orders"]
    total_orders = len(orders)
    total_revenue = 0.0
    by_cust = defaultdict(float)
    skus = set()
    for o in orders:
        for it in o["items"]:
            rev = it["qty"] * it["price"]
            total_revenue += rev
            by_cust[o["customer"]] += rev
            skus.add(it["sku"])
    best = sorted(by_cust.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
    return {
        "total_orders": total_orders,
        "total_revenue": total_revenue,
        "top_customer": best,
        "unique_skus": len(skus),
    }


def main():
    checks = []
    fn, err = load_aggregate()
    checks.append({
        "name": "client.py importable with aggregate()",
        "passed": fn is not None,
        "detail": err or "ok",
    })

    if fn is not None and os.path.isfile("sample.json"):
        exp = expected_from("sample.json")
        try:
            got = fn("sample.json")
        except Exception as e:  # noqa: BLE001
            got = None
            checks.append({"name": "aggregate runs", "passed": False,
                           "detail": f"raised {e!r}"})
        else:
            checks.append({"name": "aggregate runs", "passed": True, "detail": "ok"})
            ok_type = isinstance(got, dict)
            checks.append({"name": "returns a dict", "passed": ok_type,
                           "detail": f"type={type(got).__name__}"})
            if ok_type:
                checks.append({"name": "total_orders correct",
                               "passed": got.get("total_orders") == exp["total_orders"],
                               "detail": f"got {got.get('total_orders')!r} want {exp['total_orders']}"})
                rev_ok = isinstance(got.get("total_revenue"), (int, float)) and \
                    abs(float(got.get("total_revenue")) - exp["total_revenue"]) <= 1e-6
                checks.append({"name": "total_revenue correct", "passed": bool(rev_ok),
                               "detail": f"got {got.get('total_revenue')!r} want {exp['total_revenue']}"})
                checks.append({"name": "top_customer correct",
                               "passed": got.get("top_customer") == exp["top_customer"],
                               "detail": f"got {got.get('top_customer')!r} want {exp['top_customer']}"})
                checks.append({"name": "unique_skus correct",
                               "passed": got.get("unique_skus") == exp["unique_skus"],
                               "detail": f"got {got.get('unique_skus')!r} want {exp['unique_skus']}"})

    passed = bool(checks) and all(c["passed"] for c in checks)
    print(json.dumps({"checks": checks, "passed": passed}))
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
