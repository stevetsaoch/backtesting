# Backtesting & Market Data Infrastructure

Local quantitative backtesting workspace with automated Postgres lifecycle management, Alpaca market data ingestion (`assets`, `market_calendar`, `corporate_actions`, and monthly `1Min` parquet bars), and resumable bar data auditing.

## Quickstart

Always activate the project virtual environment first:

```bash
source .venv/bin/activate
```

### Common Commands

```bash
# 1. Full system startup (volume check -> pgdata -> docker-compose -> Postgres -> assets + calendar + corporate actions)
python startup.py

# 2. Startup + launch incremental bar audit in background (logs/audit_data.log)
python startup.py --audit-data-bg

# 3. Startup + launch FULL bar audit (every symbol-month) in background
python startup.py --full-audit-bg

# 4. Regenerate docker-compose.yml from env/config.toml only
python startup.py --compose-only

# 5. Standalone bar data audit / update
python audit_data.py                                      # incremental (respects 12h freshness & inactive skip)
python audit_data.py --symbols AAPL CBIO --force          # explicit symbols, ignore freshness
python audit_data.py --full-audit --statuses active --bg  # full audit of active stocks in background
python audit_data.py --asof - --symbols AA                # literal ticker resolution (no corporate-action remap)

# 6. Standalone metadata syncs
python -m market_data.calendar.manager
python -m market_data.corporate_actions.manager
python -m market_data.corporate_actions.manager --full-backfill

# 7. Transform audited raw monthly bars into Nautilus ParquetDataCatalog
python transform_data.py                                        # incremental (4 workers)
python transform_data.py --symbols AAPL MSFT --force            # explicit symbols, force rewrite

# 7b. Build incremental monthly ET bar summaries (1Hour & 1Day Parquet + market_data.summary_index / summary_symbols)
python -m market_data.summary.runner --workers 4
python -m market_data.summary.runner --start-ym 2024-01 --end-ym 2024-12 --jobs 1Day

# 8. Launch NiceGUI + Plotly Viewer (/, /events run review, /summary coverage & screener)
python launch_gui.py --catalog /Volumes/backtesting_main/catalog --summary-dir /Volumes/backtesting_main/summary --host 127.0.0.1 --port 8080

# 9. Run backtesting missions via the refactored CLI (IS + automatic post-IS OOS selection)
python main.py --preset docs/examples/consolidation_and_breakout_example.toml --start-date 2024-01-02 --symbol-size 3 --rounds 5
python main.py --symbols AAPL MSFT --strict-coverage --full-run --embargo-days 2
python main.py --preset consolidation_and_breakout_v1 --new-run --skip-oos
python main.py --preset consolidation_and_breakout_v1 --run-id <RUN_ID> --oos-only --oos-selector plateau_risk --oos-top-k 2
```

## Candle Viewer, `/events` & `/summary` Dashboard (NiceGUI + Plotly)

A fast, read-only local web viewer under `gui/` (no Postgres required):

- **`/` (Candle & Volume Viewer)**: fast PyArrow loader (`gui/bar_loader.py`) with filename interval pruning and vectorized 128-bit fixed-point decoding (`market_data/catalog_codec.py`), cached catalog index, instant `RTH ↔ ETH` toggling, URL deep-link support (`/?symbol=&start=&end=`), US/Eastern display, and dark theme.
- **`/events` (Run Review Dashboard)**: inspects per-run Parquet event streams via `EventReader` (`gui/event_loader.py`), showing funnel totals, Orders table, Order Lifetime timeline with linked positions, and event payload inspection.
- **`/summary` (Market Data Summary & Universe Sandbox)**: inspects `1Day` and `1Hour` ET summary Parquet files across three tabs — **Coverage & Health** (Year × Month heatmap + cached symbol/session audit), **Universe Screener** (streaming multi-month coarse pre-filter sandbox with Filter Funnel, WebGL Pass/Fail scatter, and JSON/CSV export), and **Symbol Inspector** (OHLCV + pluggable VWAP/SMA/EMA overlays with automatic prior-month warm-up, Combined Daily vs. Per-Session mode, switchable sub-panes, and deep-link to `/`).
- **Config**: reads `[nautilus]` and `[market-data]` defensively from `env/config.toml` if present, otherwise falls back to `/Volumes/backtesting_main/{catalog,summary}` (overridable via `--catalog`, `--events-dir`, or `--summary-dir`).

```bash
python launch_gui.py --catalog /Volumes/backtesting_main/catalog --summary-dir /Volumes/backtesting_main/summary --host 127.0.0.1 --port 8080
```

## Documentation Index

### System & Foundation
| Document | Contents |
|---|---|
| [docs/architecture.md](docs/architecture.md) | Whole-system architecture, package dependency layers, both Postgres ER diagrams (`market_data` + `backtesting`), and timestamp/timezone conventions |
| [docs/core_infrastructure.md](docs/core_infrastructure.md) | `config.py`, `log_config.py`, `schemas.py`, `util.py`, `protocols/provider.py`, and `mixin/mixin.py` |

### Data Platform (`market_data/`)
| Document | Contents |
|---|---|
| [docs/startup_pipeline.md](docs/startup_pipeline.md) | System startup flow, realtime `docker-compose.yml` generator, volume/`pgdata` checks, CLI flags, and function reference |
| [docs/market_data_sync.md](docs/market_data_sync.md) | `assets`, `market_calendar` (ET → UTC), and `corporate_actions` (`(id, symbol)` composite PK + JSONB) sync pipelines |
| [docs/bar_data_auditor.md](docs/bar_data_auditor.md) | Bar data audit decision tree, 4 download/replace triggers, progressive 4-count rule, `--full-audit`, and adaptive `AlpacaRateLimiter` |
| [docs/catalog_transformer.md](docs/catalog_transformer.md) | Raw monthly Parquet → Nautilus `ParquetDataCatalog` transformer, `nautilus_bar_index`, and shared `catalog_codec.py` |
| [docs/market_data_provider.md](docs/market_data_provider.md) | `market_data/provider/` integration layer (calendar, universe, corporate actions, fast catalog loader) |

### Backtesting Engine & Orchestration
| Document | Contents |
|---|---|
| [docs/backtesting_entrypoint.md](docs/backtesting_entrypoint.md) | `main.py` CLI, `preset/`, `mission/`, `oos/`, `runner.py`, and Postgres IS → OOS run/mission lifecycle |
| [docs/trading_engine_runtime.md](docs/trading_engine_runtime.md) | Per-bar runtime sequence and registry wiring for `actor/`, `strategy/`, `indicator/`, and `watchlist/` |
| [docs/signals_candidates_rules.md](docs/signals_candidates_rules.md) | `trading_signal/`, `candidate/`, `trading_rule/`, and `fee/fee.py` |
| [docs/order_position_lifecycle.md](docs/order_position_lifecycle.md) | `order/` & `position/` state transitions, composition, validation, and forced close |

### Observability & Analysis
| Document | Contents |
|---|---|
| [docs/event_system.md](docs/event_system.md) | `event/` typed schemas, buffered `EventManager`, `ParquetEventStore`, `EventReader`, and opportunity funnel |
| [docs/gui_viewer.md](docs/gui_viewer.md) | `launch_gui.py` and `gui/` three-page NiceGUI viewer (`/` candles, `/events` run review, `/summary` coverage & universe screener) |
| [docs/analysis_tools.md](docs/analysis_tools.md) | Standalone DuckDB/Streamlit filter analysis (`analysis/filter_analysis.py`) |

### Module Deep Dives (`docs/modules/`)
| Area | Modules |
|---|---|
| **Trading Engine** | [actor](docs/modules/actor.md), [strategy](docs/modules/strategy.md), [indicator](docs/modules/indicator.md), [watchlist](docs/modules/watchlist.md), [trading_signal](docs/modules/trading_signal.md), [candidate](docs/modules/candidate.md), [trading_rule](docs/modules/trading_rule.md), [order](docs/modules/order.md), [position](docs/modules/position.md), [fee](docs/modules/fee.md) |
| **Orchestration & Events** | [preset](docs/modules/preset.md), [mission](docs/modules/mission.md), [oos](docs/modules/oos.md), [event](docs/modules/event.md) |
| **Foundation & Root** | [protocols](docs/modules/protocols.md), [mixin](docs/modules/mixin.md), [root_entrypoints](docs/modules/root_entrypoints.md) |
| **Market Data (`market_data/`)** | [core](docs/modules/market_data/core.md), [db](docs/modules/market_data/db.md), [asset](docs/modules/market_data/asset.md), [calendar](docs/modules/market_data/calendar.md), [corporate_actions](docs/modules/market_data/corporate_actions.md), [data](docs/modules/market_data/data.md), [transformer](docs/modules/market_data/transformer.md), [summary](docs/modules/market_data/summary.md), [provider](docs/modules/market_data/provider.md) |
| **GUI & Analysis** | [gui](docs/modules/gui.md), [analysis](docs/modules/analysis.md) |

### Historical / Refactor Context
| Document | Contents |
|---|---|
| [docs/backtesting_mission_init.md](docs/backtesting_mission_init.md) | Pre-Postgres mission initialization flow (superseded by `backtesting_entrypoint.md`) |
| [docs/mission_refactor.md](docs/mission_refactor.md) | Phase 2 mission & preset refactor notes |
| [docs/execution_session_alignment.md](docs/execution_session_alignment.md) | Phase 3 runner & execution layer UTC↔ET session alignment notes |
| [docs/refactor_handoff.md](docs/refactor_handoff.md) | Point-in-time core refactor handoff specification |

## Running Tests

```bash
source .venv/bin/activate
python -m unittest tests/backtesting/test_session_alignment.py tests/backtesting/test_mission_refactor.py tests/backtesting/test_entry_point_and_runner.py tests/backtesting/test_preset_loader_and_expander.py tests/backtesting/test_oos_selection_and_execution.py tests/market_data/test_provider.py tests/market_data/test_startup.py tests/market_data/test_data_auditor.py tests/market_data/test_calendar_and_corporate_actions.py tests/market_data/test_asset_sync.py tests/market_data/test_catalog_transformer.py tests/market_data/test_summary.py tests/gui/test_gui_core.py tests/gui/test_events_gui.py tests/gui/test_summary_gui.py -v
```
