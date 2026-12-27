# `market_data/` Guidelines (Postgres & Data Pipelines)

These rules apply in addition to the root `AGENTS.md` when working inside `market_data/`.

## 1. Connection Pooling & Transactions (`psycopg` / `psycopg_pool`)
- Always obtain connections through `DatabasePool` (`market_data/db/pool.py`) using its `connection()` or `transaction()` context managers.
- Never leak raw connections, leave pools unclosed in standalone entrypoints, or bypass `DatabasePool` with ad-hoc `psycopg.connect(...)` calls in repositories.
- Keep transactions short and atomic: **never** hold an open database transaction across external HTTP/broker API calls or slow filesystem scans.

## 2. SQL Safety & Parameterization
- **Never** interpolate values into SQL using f-strings, `.format()`, or `%` string concatenation. Always pass bound parameters to `cur.execute(query, params)`.
- Use `psycopg.sql` (`psql`) when dynamic identifiers (table names, column names, schema names) are genuinely required.
- Avoid `SELECT *` in new queries — select explicit columns matching the repository's Pydantic schema (`market_data/schemas.py`).
- Map query rows (`dict_row`) into typed Pydantic models or explicit dataclasses at the repository boundary rather than leaking raw dicts upward.

## 3. Schema Integrity & Idempotent Pipelines
- Make sync/ingestion/upsert operations **idempotent** so retries and re-runs do not corrupt data or create duplicates (use primary/unique keys and `ON CONFLICT` clauses).
- For bulk writes, follow the established staging-table pattern (see `AssetRepository.upsert_many` in `market_data/asset/repository.py`): `CREATE TEMP TABLE ... (LIKE ... ) ON COMMIT DROP`, `COPY ... FROM STDIN`, and set-based upsert inside a single `self._db.transaction()`.
- Default new columns to `NOT NULL`; allow `NULL` only when absence has a clear semantic meaning.
- Declare explicit foreign key behaviors (`ON DELETE RESTRICT` / `CASCADE`) and index every foreign key column.

## 4. Migrations & Performance
- Avoid long table locks on existing populated tables (prefer `CREATE INDEX CONCURRENTLY` outside a transaction block when adding indexes to live tables).
- Check non-trivial or slow queries with `EXPLAIN (ANALYZE, BUFFERS)` before adding speculative optimizations or extra indexes.
- Guard empty input sequences early (return zero-count typed result models without opening unnecessary transactions or issuing empty `COPY`/SQL statements).
