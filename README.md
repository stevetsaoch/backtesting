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
```

## Documentation Index

| Document | Contents |
|---|---|
| [docs/architecture.md](docs/architecture.md) | System architecture diagram, Postgres ER diagram (all 5 `market_data` tables), and timestamp/timezone conventions |
| [docs/startup_pipeline.md](docs/startup_pipeline.md) | System startup flow, realtime `docker-compose.yml` generator, volume/`pgdata` checks, CLI flags, and function reference |
| [docs/market_data_sync.md](docs/market_data_sync.md) | `assets`, `market_calendar` (ET → UTC), and `corporate_actions` (`(id, symbol)` composite PK + JSONB) sync pipelines |
| [docs/bar_data_auditor.md](docs/bar_data_auditor.md) | Bar data audit decision tree, 4 download/replace triggers, progressive 4-count rule, `--full-audit`, and adaptive `AlpacaRateLimiter` |

## Running Tests

```bash
source .venv/bin/activate
python -m unittest tests/market_data/test_startup.py tests/market_data/test_data_auditor.py tests/market_data/test_calendar_and_corporate_actions.py tests/market_data/test_asset_sync.py -v
```
