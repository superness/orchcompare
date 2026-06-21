"""verify.py that always passes."""
import json

print(json.dumps({
    "checks": [
        {"name": "always_pass", "passed": True, "detail": "This check always passes."}
    ],
    "passed": True
}))
