"""verify.py that always fails."""
import json

print(json.dumps({
    "checks": [
        {"name": "always_fail", "passed": False, "detail": "This check always fails."}
    ],
    "passed": False
}))
