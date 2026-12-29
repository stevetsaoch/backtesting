# Module: `analysis/`

## Purpose

The `analysis/` module contains a standalone exploratory research script (`DayTradeFilterAnalysis`) using DuckDB, Plotly, and Streamlit to sweep intraday filter thresholds against local Parquet bar files.

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `analysis/filter_analysis.py` | 391 | Standalone DuckDB, Plotly, and Streamlit threshold-sweep analyzer | `DayTradeFilterAnalysis` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph An["analysis/"]
        FA["filter_analysis.py\nDayTradeFilterAnalysis"]
    end

    subgraph Ext["External Libraries"]
        EXT["numpy, duckdb, streamlit, plotly"]
    end

    FA --> EXT
```

---

## Per-File Documentation & Connections

### 1. `analysis/filter_analysis.py` (391 lines)
- **Imports From This Repo:** None (standalone script).
- **External Libraries:** `numpy`, `datetime`, `duckdb`, `streamlit`, `plotly.graph_objects`.
- **Used By (Callers):** None (not imported by `main.py`, `market_data/`, `gui/`, or `tests/`).

---

## Related Documentation
- Overview: [analysis_tools.md](../analysis_tools.md)
