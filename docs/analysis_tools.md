# Offline analysis tools (`analysis/`)

This reference document describes the standalone exploratory analysis utility under `analysis/`.

---

## `analysis/filter_analysis.py`

### Purpose
`DayTradeFilterAnalysis` uses **DuckDB**, **Plotly**, and **Streamlit** to evaluate how candidate intraday filter thresholds (trading value, amplitude, intraday absolute change, and overnight gap) affect the number of qualifying symbols per trading day across local Parquet bar files.

### Workflow

```mermaid
flowchart LR
    PQ[("Local symbol Parquet files\n<data_root_dir>/<symbol>/<pattern>")] --> DUCK["DuckDB\nSELECT DISTINCT ON (date)"]
    DUCK --> MET["Threshold Sweeps\ntrading_value_lower_limit\namplitude_upper_limit\nintraday_absolute_change_upper_limit\ngap_upper_limit"]
    MET --> PLOT["Plotly scatter figures\n(qualifying symbol count per day)"]
    PLOT --> ST["Streamlit display"]
```

### Key Symbol
- `DayTradeFilterAnalysis`: loads daily/intraday distinct rows via DuckDB and plots qualifying symbol counts for each configured threshold list.

> **Note:** `analysis/filter_analysis.py` is an older standalone research script (it expects direct Parquet paths and Streamlit, and is not wired into `main.py` or `market_data/provider/`).
