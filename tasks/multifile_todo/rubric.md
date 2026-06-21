# Rubric — multifile_todo

Score the solution on:

- **Functionality**: `add`, `list`, and `done` all work as specified via `python cli.py`.
- **Output format**: list lines match `<n>. [ ] text` / `<n>. [x] text` with 1-based numbering.
- **Persistence**: tasks survive across invocations in `todos.json`.
- **Decomposition**: storage logic lives in its own module, imported by `cli.py` (rewards clean separation).
- **Robustness**: handling of missing file on first run, invalid task numbers, and empty list is sensible.
- **Quality**: readable argument parsing, no duplicated I/O logic, standard library only.
