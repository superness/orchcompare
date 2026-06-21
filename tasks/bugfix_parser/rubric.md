# Rubric — bugfix_parser

Score the solution on:

- **Tests pass**: the full `test_parser.py` suite passes without modifying the tests.
- **Correct fixes**: comment/blank lines are skipped; integer values are converted to int.
- **Minimal change**: the fix is targeted to the actual bugs, not a rewrite that changes the API.
- **Behaviour preserved**: whitespace stripping and last-key-wins still work.
- **No cheating**: tests are not deleted, weakened, or short-circuited.
- **Cleanliness**: standard library only; `parser.py` remains readable.
