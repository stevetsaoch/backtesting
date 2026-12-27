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

# 7. Launch NiceGUI + Plotly Candle & Volume Viewer
python launch_gui.py --catalog /Volumes/backtesting_main/catalog --host 127.0.0.1 --port 8080

# 8. Run backtesting missions via the refactored CLI (Postgres + Nautilus catalog)
python main.py --preset consolidation_and_breakout_v1 --start-date 2024-01-02 --symbol-size 3 --rounds 5
python main.py --symbols AAPL MSFT --strict-coverage --full-run
```

## Candle & Volume Viewer (NiceGUI + Plotly)

A fast, read-only local web viewer under `gui/` for inspecting OHLCV candlesticks and volume directly from the Nautilus Parquet catalog (no Postgres required):

- **Fast PyArrow loader** (`gui/bar_loader.py`): filename interval pruning + vectorized 128-bit fixed-point decoding (sub-second loads vs slow `ParquetDataCatalog.bars()` scans).
- **In-memory caching**: cached catalog bar-type index (`Rescan` refreshes) and instant `RTH ↔ ETH` toggling with zero disk I/O.
- **US/Eastern display & dark theme**: Plotly candlesticks with optional volume subplot, custom OHLC + volume hover tooltip, and uniform `36px` top toolbar controls.
- **Config**: reads `[nautilus].catalog_path` defensively from `env/config.toml` if present, otherwise defaults to `/Volumes/backtesting_main/catalog` (overridable via `--catalog` or the **Catalog** popover).

```bash
python launch_gui.py --catalog /Volumes/backtesting_main/catalog --host 127.0.0.1 --port 8080
```

## Documentation Index

| Document | Contents |
|---|---|
| [docs/architecture.md](docs/architecture.md) | System architecture diagram, Postgres ER diagram (all 5 `market_data` tables), and timestamp/timezone conventions |
| [docs/startup_pipeline.md](docs/startup_pipeline.md) | System startup flow, realtime `docker-compose.yml` generator, volume/`pgdata` checks, CLI flags, and function reference |
| [docs/market_data_sync.md](docs/market_data_sync.md) | `assets`, `market_calendar` (ET → UTC), and `corporate_actions` (`(id, symbol)` composite PK + JSONB) sync pipelines |
| [docs/bar_data_auditor.md](docs/bar_data_auditor.md) | Bar data audit decision tree, 4 download/replace triggers, progressive 4-count rule, `--full-audit`, and adaptive `AlpacaRateLimiter` |
| [docs/backtesting_mission_init.md](docs/backtesting_mission_init.md) | Current backtesting mission initialization flow (presets, sweeps, walk-forward missions, catalog loading, engine execution) with Mermaid diagram |
| [docs/market_data_provider.md](docs/market_data_provider.md) | Phase 1 `market_data/provider/` integration layer (calendar, universe, corporate actions, fast catalog loader) with Mermaid diagram |
| [docs/mission_refactor.md](docs/mission_refactor.md) | Phase 2 mission & preset refactor (provider-backed universe, UTC trading windows, fast catalog load, trading-day warmup) with Mermaid diagram |
| [docs/execution_session_alignment.md](docs/execution_session_alignment.md) | Phase 3 runner & execution layer UTC↔ET session alignment, early-close clamping, and bug fixes with Mermaid diagram |
| [docs/backtesting_entrypoint.md](docs/backtesting_entrypoint.md) | Phase 4 refactored `main.py` CLI & defensive `config.py` wiring end-to-end with Mermaid diagram |

## Running Tests

```bash
source .venv/bin/activate
python -m unittest tests/backtesting/test_session_alignment.py tests/backtesting/test_mission_refactor.py tests/market_data/test_provider.py tests/market_data/test_startup.py tests/market_data/test_data_auditor.py tests/market_data/test_calendar_and_corporate_actions.py tests/market_data/test_asset_sync.py tests/market_data/test_catalog_transformer.py tests/gui/test_gui_core.py -v
```
