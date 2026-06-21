"""verify.py that checks for output.txt in the workspace."""
import json
import os

exists = os.path.exists("output.txt")
detail = "output.txt found" if exists else "output.txt not found"

print(json.dumps({
    "checks": [
        {"name": "output_exists", "passed": exists, "detail": detail}
    ],
    "passed": exists
}))
