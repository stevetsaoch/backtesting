# Module: `market_data/db/`

## Purpose

The `market_data/db/` subpackage manages the local PostgreSQL 17 Docker lifecycle (`compose.py`), connection pooling (`pool.py`), and idempotent schema initialization (`init_db.py` executing `market_data/db/init.sql`).

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `market_data/db/compose.py` | 94 | Renders & atomically writes `docker-compose.yml` (`0o600`) from `PostgresConfig` | `REPO_ROOT`, `DEFAULT_COMPOSE_PATH`, `DEFAULT_INIT_SQL_REL`, `_yaml_quote()`, `render_docker_compose()`, `write_docker_compose()` |
| `market_data/db/init_db.py` | 20 | Runs `market_data/db/init.sql` via `DatabasePool` | `INIT_SQL_PATH`, `init_schema()` |
| `market_data/db/pool.py` | 74 | `psycopg_pool` wrapper providing `connection()` and `transaction()` context managers | `build_conninfo()`, `DatabasePool` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        MAIN["main.py"]
        START["market_data/startup.py"]
        REPOS["market_data/{asset,calendar,corporate_actions,data,transformer,summary}/repository.py"]
        MSTO["mission/store.py"]
        TST["tests/market_data/test_startup.py"]
    end

    subgraph DB["market_data/db/"]
        COMP["compose.py"]
        INIT["init_db.py"]
        POOL["pool.py"]
    end

    subgraph Repo["Imports From This Repo"]
        CFG["config.py (POSTGRES_CONFIG)"]
        SCH["schemas.py (PostgresConfig)"]
    end

    MAIN --> POOL
    START --> COMP
    START --> INIT
    START --> POOL
    REPOS --> POOL
    MSTO --> POOL
    TST --> COMP
    INIT --> POOL
    INIT --> CFG
    COMP --> CFG
    COMP --> SCH
    POOL --> SCH
```

---

## Per-File Documentation & Connections

- **`market_data/db/compose.py` (94L)** — imports `config.POSTGRES_CONFIG`, `schemas.PostgresConfig`. Used by `market_data/db/__init__.py`, `market_data/startup.py` (line 29), `tests/market_data/test_startup.py` (line 13).
- **`market_data/db/init_db.py` (20L)** — imports `config.POSTGRES_CONFIG`, `market_data.db.pool.DatabasePool`. Used by `market_data/db/__init__.py` (line 6) and callers importing `init_schema`.
- **`market_data/db/pool.py` (74L)** — imports `schemas.PostgresConfig`. Used by `main.py` (121), `mission/store.py` (11), and every repository under `market_data/*/repository.py`.

---

## Related Documentation
- Full ER diagrams: [architecture.md](../../architecture.md)
- Startup pipeline: [startup_pipeline.md](../../startup_pipeline.md)
