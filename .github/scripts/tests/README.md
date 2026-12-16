# Tests

Unit tests for the shared, dependency-light modules that join and price the
data (Finding #57). These are pure functions — no network, no data files — so
they run anywhere with just `pytest`.

## Run

```
cd .github/scripts
pip install pytest        # not otherwise a project dependency
python -m pytest -q
```

`conftest.py` puts `helpers/` on `sys.path`, so the tests import the shared
modules by name (`import names`, `import rest_edge`).

## Coverage

- `test_names.py` — `names.py`: `normalize_name`, `normalize_name_loose`,
  `fold_accents`, `odds_contains` (accent/dot-tolerant team matching that
  Findings #5 and #28 turned on), and the 32-team data dicts.
- `test_rest_edge.py` — `rest_edge.py`: the American-odds conversions,
  `profit`/`breakeven`, `home_ml_average` (prob-space consensus), and the
  `is_rest_edge` / `is_emerging_edge` / `is_cancelled` signal predicates.

These are the functions the audit verified by hand repeatedly; the tests pin
that behavior so a future refactor can't silently change what the product
bets or how it grades.
