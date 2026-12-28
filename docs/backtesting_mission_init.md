# Backtesting Mission Initialization Flow

> [!NOTE]
> **Historical document:** This reflects the earlier mission initialization flow prior to the Postgres `backtesting.*` schema refactor. For the current entrypoint and run/mission lifecycle, see [backtesting_entrypoint.md](backtesting_entrypoint.md). (Current)

Documents the current end-to-end process for initializing and executing a backtesting mission from `main.py` through `preset/`, `mission/`, and `runner.py`.

## End-to-End Flowchart

```mermaid
flowchart TD
    M["main.py"] --> P1["1. PresetRegistry.load_all()\npreset/registry.py"]
    P1 --> P1a["Scan ./preset/presets/*.py\n(skip _*.py), dynamic import,\ncollect PresetOutbound instances"]
    P1a --> P2["2. PresetRepository.save_presets()\npreset/repository.py"]
    P2 --> P2a["_find_sweeps() + _expand()\nCartesian product over SweepConfig\n(clear sweep = None)"]
    P2a --> PF[("presets.parquet\n&lt;record_root&gt;/&lt;preset_name&gt;/presets.parquet")]

    PF --> MM["3. MissionManager.__init__()\nmission/manager.py"]
    MM --> MM1["_read_outbound_presets()\nindex rows as '1', '2', ..."]
    MM1 --> BM["4. MissionManager.build_missions()"]
    BM --> WF["_generate_walk_forward_windows()\ncycles 1..N with 'is' & 'oos' ranges\n(00:00:00 .. 23:59:59)"]
    WF --> IS_LOOP["For each cycle, preset, IS window"]
    IS_LOOP --> SYM["_get_symbols(start_dt)\nDuckDB read_parquet on legacy\n&lt;symbol_file_path&gt;/&lt;YYYY-MM-01&gt;&lt;pattern&gt;"]
    SYM --> INP["_outbound_preset_to_inbound_preset()\nBuild PresetInbound (adds symbols to CatalogPresetInbound)"]
    INP --> IS_ROW["Append IS row:\nname='c|k|is|prest|p_index', oos=False, is_finished=False"]
    WF --> OOS_ROW["Append OOS placeholder row:\nname='c|k|oos', preset_index=None, oos=True, is_finished=False"]
    IS_ROW --> MF[("missions.parquet\n&lt;record_root&gt;/&lt;preset_name&gt;/missions.parquet")]
    OOS_ROW --> MF

    MF --> RUN["5. BacktestingRunner.cycle_run()\n/ debug_cycle_run() (runner.py)"]
    RUN --> RM["_read_missions()\nFilter is_finished == False"]
    RM --> MI["Validate row -> MissionInbound\n(NaN -> None)"]
    MI --> MB["6. MissionConfigBuilder.mission_build()\n/ debug_build() (mission/builder.py)"]
    MB --> MB1["Build indicator fields/metas,\nsignal factors/metas, ranking,\ntrading_rule, managers, venue, backtesting_config"]
    MB1 --> CAT["Build CatalogConfig:\nParquetDataCatalog(preset.catalog_path)\nwarmup_start = data_start + delta\nLoad instruments & bars via catalog.bars()"]
    CAT --> MO["Return deep-copied MissionOutbound\n& _reset() builder state"]

    MO --> OOS_CHK{"mission_config.oos?"}
    OOS_CHK -- "Yes" --> RET["Return early\n(current behavior)"]
    OOS_CHK -- "No" --> ENG["7. BacktestEngine setup & run()\nSharedInfo, EventManager, Actor, Strategy,\nvenue, instruments, bars"]
    ENG --> UPD["MissionManager.update_mission_status()\nDuckDB COPY -> tmp.missions.parquet -> os.replace"]
    UPD --> RPT["create_tearsheet()\n&lt;mission_file_path&gt;/reports/&lt;mission&gt;.html"]
```

---

## Step-by-Step Reference

| Step | Component | File | Key Operations & Artifacts |
|---|---|---|---|
| **1. Load Presets** | `PresetRegistry` | `preset/registry.py` | Dynamically imports `preset/presets/*.py` and extracts `PresetOutbound` variables (`stem` if 1, `stem_1..N` if multiple). |
| **2. Expand Sweeps** | `PresetRepository` | `preset/repository.py` | Recursively finds `SweepConfig` fields, expands via `itertools.product`, writes `<record_root>/<preset_name>/presets.parquet`. |
| **3. Init MissionManager** | `MissionManager` | `mission/manager.py` | Loads `presets.parquet` into `dict[str, PresetOutbound]`; stores walk-forward parameters and legacy symbol parquet path/pattern. |
| **4. Build Missions** | `MissionManager.build_missions()` | `mission/manager.py` | Generates IS/OOS walk-forward windows, queries distinct symbols per IS window start month via DuckDB on legacy `_missions/*.parquet`, appends OOS placeholder rows, writes `missions.parquet`. |
| **5. Read Pending Missions** | `MissionManager.get_mission_configs()` | `mission/manager.py` | Filters `missions.parquet` where `is_finished == False` and validates each row into `MissionInbound`. |
| **6. Build Runtime Config** | `MissionConfigBuilder` | `mission/builder.py` | Assembles domain configs (`indicator`, `trading_signal`, `candidate`, `trading_rule`, `venue`, `managers`, `backtesting_config`) and loads `instruments` + `bars` from `ParquetDataCatalog`. |
| **7. Execute & Record** | `BacktestingRunner` | `runner.py` | Shares `SharedInfo` (`trading_rule`, `order_ticket_book`) per mission `name`, runs `BacktestEngine`, marks `is_finished = true` atomically via DuckDB, saves HTML tearsheet. |

---

## Current Legacy Touchpoints (To Refactor)

- **Symbol universe**: `MissionManager._get_symbols()` still reads legacy `/Volumes/backtesting_main/data/_missions/10_20_1min/<YYYY-MM-01> 00:00:00|1|minute|23|day.parquet` files via DuckDB instead of `market_data.assets` + `market_data.nautilus_bar_index`.
- **Catalog loading**: `MissionConfigBuilder` reads `ParquetDataCatalog.bars()` directly without checking `market_data.nautilus_bar_index` status or using the fast PyArrow loader pattern from `gui/bar_loader.py`.
- **Hardcoded paths & top-level execution**: `main.py` hardcodes `/Volumes/backtesting_main/record` and runs `build_missions()` / `debug_cycle_run()` at import time; `preset/presets/consolidation_and_breakout_example.py` hardcodes `/Volumes/backtesting_main/catalog`.
- **OOS handling**: `runner.py` returns early when `mission_config.oos` is `True`.
- **Timezone alignment**: Walk-forward windows (`00:00:00`–`23:59:59`) and session rules (`09:30`–`16:00` ET) are not yet mapped through `market_data.market_calendar` (`open_utc`/`close_utc`).
