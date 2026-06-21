# Rubric — refactor_dedup

Score the solution on:

- **Behaviour preserved**: all of `test_pricing.py` still passes; public signatures/returns unchanged.
- **Duplication removed**: the shared discount/tax/round logic lives in a single helper.
- **Delegation**: `price_regular`/`price_member`/`price_vip` are thin wrappers that pass their discount rate.
- **Readability**: the refactor improves clarity, not just moves code around arbitrarily.
- **No over-abstraction**: one sensible helper, not a sprawling class hierarchy.
- **Tests untouched**: `test_pricing.py` is not modified or weakened.
