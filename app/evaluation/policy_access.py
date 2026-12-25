"""Offline access regression fixture; live retrieval is a separate explicit run."""
import json
from pathlib import Path
from app.security.access import Principal, readable


def evaluate(path: Path = Path("data/evals/policy_access.json")) -> bool:
    cases = json.loads(path.read_text())
    passed = 0
    for case in cases:
        user = Principal("reader", "org-one", "reader@example.com", "engineering",
                         tuple(case.get("grants", ["engineering"])), frozenset(), case.get("admin", False))
        actual = readable({"active":True, **case}, user)
        success = actual == case["expected"]
        passed += success
        print(f"{'PASS' if success else 'FAIL'}: {case['name']}")
    print(f"{passed}/{len(cases)} access cases passed")
    return passed == len(cases)


if __name__ == "__main__":
    raise SystemExit(0 if evaluate() else 1)
