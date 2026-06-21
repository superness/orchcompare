# Rubric — mini_calculator

Score the solution on:

- **Correctness**: precedence, associativity, parentheses, and decimals all evaluate correctly.
- **No eval**: parsing/evaluation is implemented by hand, not via `eval`/`exec` or a library.
- **Decomposition**: tokenizing/parsing and evaluation are separated across modules; `calc.evaluate` is the entry point.
- **Robustness**: tolerates whitespace; nested parentheses work; division yields exact values.
- **Design quality**: a clean grammar/recursive-descent (or shunting-yard) approach, not ad-hoc string hacks.
- **Cleanliness**: standard library only; readable, well-named functions.
