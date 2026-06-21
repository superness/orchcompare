# Rubric — json_api_client

Score the solution on:

- **Correctness**: total_orders, total_revenue, top_customer, and unique_skus match the data.
- **Revenue logic**: revenue is qty*price summed correctly per item and per customer.
- **Tie-breaking**: top_customer ties resolve alphabetically (first by name).
- **Structure**: `aggregate(path)` takes a path and returns the dict; no hardcoded answers.
- **Robustness**: parses nested items, aggregates with appropriate data structures (sets/dicts).
- **Cleanliness**: standard library only; no unnecessary I/O or side effects.
