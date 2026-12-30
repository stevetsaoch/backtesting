# Backtesting and market data infrastructure

This repository is a local quantitative backtesting workspace. It manages a local PostgreSQL 17 instance, ingests Alpaca market data (`assets`, `market_calendar`, `corporate_actions`, and monthly `1Min` Parquet bars), audits bar files, transforms bars into a NautilusTrader catalog, builds monthly US Eastern summaries, runs walk-forward backtests, and serves a read-only NiceGUI viewer.

## Timezone conventions

NautilusTrader runs internally in UTC. Raw bars, catalog bars, and event timestamps are stored in UTC. User and config input datetimes (such as `trading_start` and `daily_reset_at`) may be specified in US Eastern (`America/New_York`). The viewer displays market and event times in US Eastern.

## Quickstart

Activate the project virtual environment before you run any command:

```bash
source .venv/bin/activate
```

Run the common workflows in order:

```bash
# 1. Start Postgres and sync assets, calendar, and corporate actions
python startup.py

# 2. Run startup and launch an incremental bar audit in the background (logs/audit_data.log)
python startup.py --audit-data-bg

# 3. Run startup and launch a full bar audit (every symbol-month) in the background
python startup.py --full-audit-bg

# 4. Run startup and aggregate 1Hour and 1Day ET summaries synchronously
python startup.py --run-summary

# 5. Regenerate docker-compose.yml from env/config.toml only
python startup.py --compose-only

# 6. Run a standalone bar data audit or update
python audit_data.py
python audit_data.py --symbols AAPL CBIO --force
python audit_data.py --full-audit --statuses active --bg
python audit_data.py --asof - --symbols AA

# 7. Run standalone metadata syncs
python -m market_data.calendar.manager
python -m market_data.corporate_actions.manager
python -m market_data.corporate_actions.manager --full-backfill

# 8. Transform audited raw monthly bars into Nautilus ParquetDataCatalog
python transform_data.py
python transform_data.py --symbols AAPL MSFT --force

# 8b. Recover failed/missing_raw error files (targeted audit -> transform)
python repair_errors.py --dry-run
python repair_errors.py --timeframe 1Min --bg --log-file logs/repair_errors.log

# 9. Build incremental monthly ET bar summaries (1Hour and 1Day Parquet)
python -m market_data.summary.runner --workers 4
python -m market_data.summary.runner --start-ym 2024-01 --end-ym 2024-12 --jobs 1Day

# 10. Launch the NiceGUI and Plotly viewer (/, /events, /summary)
python launch_gui.py --catalog /Volumes/backtesting_main/catalog --summary-dir /Volumes/backtesting_main/summary --host 127.0.0.1 --port 8080

# 11. Run backtesting missions (in-sample plus automatic out-of-sample selection)
python main.py --preset docs/examples/consolidation_and_breakout_example.toml --start-date 2024-01-02 --symbol-size 3 --rounds 5
python main.py --symbols AAPL MSFT --strict-coverage --full-run --embargo-days 2
python main.py --preset consolidation_and_breakout_v1 --new-run --skip-oos
python main.py --preset consolidation_and_breakout_v1 --run-id <RUN_ID> --oos-only --oos-selector plateau_risk --oos-top-k 2
```

## Local web viewer

The `gui/` package provides a read-only NiceGUI and Plotly web application. Routes `/`, `/events`, and `/summary` do not require PostgreSQL; `/data` uses optional strictly read-only PostgreSQL with graceful offline disk fallback.

- **Viewer (`/`)**: Loads bars with PyArrow (`gui/bar_loader.py`), prunes Parquet files by filename interval, decodes 128-bit fixed-point columns (`market_data/catalog_codec.py`), caches the catalog index, toggles RTH and ETH sessions in memory, accepts URL deep-links (`/?symbol=&start=&end=`), and displays US Eastern time.
- **Events (`/events`)**: Reads per-run Parquet event streams through `EventReader` (`gui/events/` behind the `gui/event_loader.py` and `gui/events_page.py` facades). It displays opportunity funnel totals, an Orders table, an Order Lifetime timeline with linked positions, and an event payload inspector.
- **Summary (`/summary`)**: Reads `1Day` and `1Hour` US Eastern summary Parquet files (`gui/summary/` behind the `gui/summary_loader.py` and `gui/summary_page.py` facades). It provides three tabs:
  - **Coverage & Health**: Displays a Year by Month heatmap and cached symbol or session audits.
  - **Universe Screener**: Streams multi-month pre-filters with a Filter Funnel, WebGL scatter plot, and JSON or CSV export.
  - **Symbol Inspector**: Renders OHLCV bars with pluggable VWAP, SMA, and EMA overlays, automatic prior-month warm-up, combined daily or per-session modes, and deep-links to `/`.
- **Data Status (`/data`)**: Inspects asset metadata, raw monthly bar audit status, and transformed catalog sync status (`gui/data_status/` behind `gui/data_status_page.py`) via optional read-only Postgres (`connect_timeout=2s`, `statement_timeout=10000ms`), SQL-side KPI rollups, two-stage server-side pagination (`200` rows/page with `Prev`/`Next` controls), lazy Raw Files tab loading, async single-symbol drill-down queries, a 1.5s time-bounded `os.scandir` offline disk fallback, and on-demand disk verification.

The viewer reads `[nautilus]` and `[market-data]` from `env/config.toml` when that file exists. Otherwise it falls back to `/Volumes/backtesting_main/catalog` and `/Volumes/backtesting_main/summary`. Override paths with `--catalog`, `--events-dir`, or `--summary-dir`.

## Documentation index

### System and foundation

| Document | Contents |
|---|---|
| [docs/architecture.md](docs/architecture.md) | Whole-system architecture, package dependency layers, Postgres ER diagrams (`market_data` and `backtesting`), and timezone conventions |
| [docs/core_infrastructure.md](docs/core_infrastructure.md) | Lazy `config.py`, explicit `log_config.py`, `schemas.py`, `util.py`, `protocols/provider.py`, and `mixin/mixin.py` |

### Data platform (`market_data/`)

| Document | Contents |
|---|---|
| [docs/startup_pipeline.md](docs/startup_pipeline.md) | System startup flow, `docker-compose.yml` generator, volume and `pgdata` checks, CLI flags (including `--run-summary`), and function reference |
| [docs/market_data_sync.md](docs/market_data_sync.md) | `assets`, `market_calendar` (ET to UTC), and `corporate_actions` sync pipelines |
| [docs/bar_data_auditor.md](docs/bar_data_auditor.md) | `market_data/data/auditor/` package, audit decision tree, four download triggers, progressive 4-count rule, `--full-audit`, and `AlpacaRateLimiter` |
| [docs/catalog_transformer.md](docs/catalog_transformer.md) | Raw monthly Parquet to Nautilus `ParquetDataCatalog` transformer, `nautilus_bar_index`, and shared `catalog_codec.py` |
| [docs/market_data_provider.md](docs/market_data_provider.md) | `market_data/provider/` integration layer (calendar, universe, corporate actions, and catalog loader) |

### Backtesting engine and orchestration

| Document | Contents |
|---|---|
| [docs/backtesting_entrypoint.md](docs/backtesting_entrypoint.md) | `main.py` CLI, `preset/`, `mission/`, `oos/`, `runner.py`, and PostgreSQL IS to OOS lifecycle |
| [docs/trading_engine_runtime.md](docs/trading_engine_runtime.md) | Per-bar runtime sequence, alert ordering, and registry wiring for `actor/`, `strategy/`, `indicator/`, and `watchlist/` |
| [docs/signals_candidates_rules.md](docs/signals_candidates_rules.md) | `trading_signal/`, `candidate/`, `trading_rule/`, and `fee/fee.py` |
| [docs/order_position_lifecycle.md](docs/order_position_lifecycle.md) | `order/` (including `order/helpers.py`) and `position/` state transitions, sizing, validation, and forced close |

### Observability and analysis

| Document | Contents |
|---|---|
| [docs/event_system.md](docs/event_system.md) | `event/` typed schemas, buffered `EventManager`, `ParquetEventStore`, `EventReader`, and opportunity funnel |
| [docs/gui_viewer.md](docs/gui_viewer.md) | `launch_gui.py` and `gui/` three-page NiceGUI viewer, including `gui/events/` and `gui/summary/` submodules |
| [docs/analysis_tools.md](docs/analysis_tools.md) | Standalone DuckDB, Plotly, and Streamlit filter analysis (`analysis/filter_analysis.py`) |

### Module reference (`docs/modules/`)

| Area | Modules |
|---|---|
| Trading engine | [actor](docs/modules/actor.md), [strategy](docs/modules/strategy.md), [indicator](docs/modules/indicator.md), [watchlist](docs/modules/watchlist.md), [trading_signal](docs/modules/trading_signal.md), [candidate](docs/modules/candidate.md), [trading_rule](docs/modules/trading_rule.md), [order](docs/modules/order.md), [position](docs/modules/position.md), [fee](docs/modules/fee.md) |
| Orchestration and events | [preset](docs/modules/preset.md), [mission](docs/modules/mission.md), [oos](docs/modules/oos.md), [event](docs/modules/event.md) |
| Foundation and root | [protocols](docs/modules/protocols.md), [mixin](docs/modules/mixin.md), [root_entrypoints](docs/modules/root_entrypoints.md) |
| Market data (`market_data/`) | [core](docs/modules/market_data/core.md), [db](docs/modules/market_data/db.md), [asset](docs/modules/market_data/asset.md), [calendar](docs/modules/market_data/calendar.md), [corporate_actions](docs/modules/market_data/corporate_actions.md), [data](docs/modules/market_data/data.md), [transformer](docs/modules/market_data/transformer.md), [summary](docs/modules/market_data/summary.md), [provider](docs/modules/market_data/provider.md) |
| GUI and analysis | [gui](docs/modules/gui.md), [analysis](docs/modules/analysis.md) |

### Historical refactor context

| Document | Contents |
|---|---|
| [docs/backtesting_mission_init.md](docs/backtesting_mission_init.md) | Pre-Postgres mission initialization flow (superseded by `docs/backtesting_entrypoint.md`) |
| [docs/mission_refactor.md](docs/mission_refactor.md) | Phase 2 mission and preset refactor notes |
| [docs/execution_session_alignment.md](docs/execution_session_alignment.md) | Phase 3 runner and execution layer UTC and ET alignment notes |
| [docs/refactor_handoff.md](docs/refactor_handoff.md) | Point-in-time core refactor handoff specification |

## Running tests

Subdirectories under `tests/` do not contain `__init__.py` files, so `unittest discover` does not collect them automatically. Pass explicit test file paths to `python -m unittest`.

There are 24 test files across `tests/backtesting/`, `tests/gui/`, and `tests/market_data/`. Regenerate this list with `find tests -name 'test_*.py' | sort`.

```bash
source .venv/bin/activate
python -m unittest \
	tests/backtesting/test_cleanup_and_analysis_fixes.py \
	tests/backtesting/test_entry_point_and_runner.py \
	tests/backtesting/test_event_manager.py \
	tests/backtesting/test_event_reader.py \
	tests/backtesting/test_event_schemas.py \
	tests/backtesting/test_mission_refactor.py \
	tests/backtesting/test_oos_selection_and_execution.py \
	tests/backtesting/test_order_sizing_and_lifecycle.py \
	tests/backtesting/test_preset_loader_and_expander.py \
	tests/backtesting/test_runner_and_oos_hardening.py \
	tests/backtesting/test_session_alignment.py \
	tests/backtesting/test_strategy_lifecycle_fixes.py \
	tests/backtesting/test_trading_engine_fixes.py \
	tests/backtesting/test_watchlist_calendar_config_fixes.py \
	tests/gui/test_events_gui.py \
	tests/gui/test_gui_core.py \
	tests/gui/test_summary_gui.py \
	tests/market_data/test_asset_sync.py \
	tests/market_data/test_calendar_and_corporate_actions.py \
	tests/market_data/test_catalog_transformer.py \
	tests/market_data/test_data_auditor.py \
	tests/market_data/test_provider.py \
	tests/market_data/test_startup.py \
	tests/market_data/test_summary.py \
	-v
```
