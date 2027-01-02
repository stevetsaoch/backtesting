# `gui/` Guidelines (NiceGUI + Plotly)

These rules apply in addition to the root `AGENTS.md` when working inside `gui/`.

## 1. Non-Blocking UI & Event Loop Safety
- Keep blocking disk I/O, Parquet/PyArrow loading, and heavy DataFrame processing off the NiceGUI event loop (use `nicegui.run.io_bound` / `nicegui.run.cpu_bound` as appropriate).
- Guard async callbacks and UI updates against client disconnects or stale/replaced elements; handle cancellation and missing data gracefully.
- Surface errors and empty states visibly in the UI (e.g., clear status text or notification) while logging technical details—never leave controls stuck in a loading state or silently fail.

## 2. State & Module Boundaries
- Keep viewer state centralized in `ViewerState` (`gui/app.py`) and typed Pydantic DTOs in `gui/models.py`.
- Preserve separation of concerns:
  - `gui/settings.py` — defensive config loading
  - `gui/discovery.py` — catalog/symbol discovery
  - `gui/bar_loader.py` — data loading and in-memory filtering
  - `gui/components/` — reusable UI and Plotly figure builders
  - `gui/app.py` — layout wiring and reactive event handlers
- Do not embed raw data-loading or heavy computation logic directly inside NiceGUI button/callback lambdas.

## 3. Defensive Config & Independence
- Routes `/viewer`, `/events`, `/summary`, `/studio/indicators`, `/studio/signals`, `/studio/presets`, `/results`, and `/parquet` must remain 100% independent of Postgres.
- `/runs` (`gui/runs/`) executes backtests out-of-process via `RunJobManager` invoking `backtest run --preset ... --mode ...` with duplicate `run_id` write guards and graceful `SIGTERM` cancellation; disk run scanning runs off the event loop via `nicegui.run.io_bound`.
- **Narrow exception (`/` and `/data` only):** The Assets & Data File Status page (`/` home route, also aliased at `/data`) may open strictly read-only Postgres connections (`options="-c default_transaction_read_only=on -c statement_timeout=10000"`, `connect_timeout=2`) using optional `[database.postgres]` settings from `env/config.toml`, using SQL-side KPI rollups, two-stage server-side pagination (`200` rows/page), lazy Raw Files loading, and async single-symbol drill-down queries. It must degrade gracefully to a 1.5s time-bounded `os.scandir` **DB Offline (Disk Only)** fallback banner when Postgres is unreachable or unconfigured.
- Preserve defensive settings loading in `gui/settings.py`: the viewer must remain launchable via CLI overrides even when `./env/config.toml` is absent.

## 4. UI & Plotly Consistency
- Match existing dark-theme conventions (`BG_COLOR`, `.viewer-card`, primary/secondary colors) and uniform `36px` top toolbar control heights.
- Avoid unnecessary disk I/O or full state reloads on view-only toggles (filter/slice in-memory data when raw data is already loaded).
- Validate empty DataFrames before constructing Plotly traces or computing axis ranges.
