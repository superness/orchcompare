# Rubric — csv_stats

Score the solution on:

- **Correctness**: mean, median, and max of the `score` column are computed correctly.
- **Median logic**: even-length median averages the two middle values; sorting is handled.
- **Output format**: `stats.json` contains exactly the keys `mean`, `median`, `max` with numeric values.
- **Robustness**: parses the CSV header by name (not fragile positional indexing); handles int/decimal scores.
- **Determinism**: re-running produces the same output; no reliance on row order in the file.
- **Cleanliness**: no extra dependencies beyond the standard library; no stray files.
