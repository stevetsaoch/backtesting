"""Postgres-free artifact loaders and deep-link builders for ``/results``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pandas as pd
import plotly.graph_objects as go
from pydantic import BaseModel, ConfigDict, Field


class RunArtifacts(BaseModel):
    """Structured read-only view over a run directory's Parquet/JSON/HTML artifacts."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_dir: str
    oos_summary: dict[str, Any] = Field(default_factory=dict)
    evaluations: list[dict[str, Any]] = Field(default_factory=list)
    trials: list[dict[str, Any]] = Field(default_factory=list)
    prefilter_audit: dict[str, Any] = Field(default_factory=dict)
    report_paths: tuple[str, ...] = ()


def _read_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    except (OSError, json.JSONDecodeError):
        return {}


def _read_parquet_records(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        df = pd.read_parquet(path)
        return [{str(k): v for k, v in row.items()} for row in df.to_dict(orient="records")]
    except (OSError, ValueError):
        return []


def load_run_artifacts(run_dir: Path) -> RunArtifacts:
    """Load run summary, leaderboard evaluations, trials, prefilter audit, and reports."""
    reports_dir = run_dir / "reports"
    report_paths = (
        tuple(str(p) for p in sorted(reports_dir.glob("*.html")))
        if reports_dir.is_dir()
        else ()
    )
    return RunArtifacts(
        run_dir=str(run_dir),
        oos_summary=_read_json_dict(run_dir / "oos_summary.json"),
        evaluations=_read_parquet_records(run_dir / "preset_evaluations.parquet"),
        trials=_read_parquet_records(run_dir / "optimization_trials.parquet"),
        prefilter_audit=_read_json_dict(run_dir / "prefilter_audit.json"),
        report_paths=report_paths,
    )


def build_trade_viewer_url(
    *,
    symbol: str,
    start: str = "",
    end: str = "",
    run_dir: str = "",
    mission_id: str = "",
    trade_id: str = "",
) -> str:
    """Build 1-click deep link from ``/results`` back to ``/viewer`` with trade overlay params."""
    params = {
        k: v
        for k, v in {
            "symbol": symbol,
            "start": start,
            "end": end,
            "run_dir": run_dir,
            "mission_id": mission_id,
            "trade_id": trade_id,
        }.items()
        if v
    }
    return "/viewer?" + urlencode(params) if params else "/viewer"


def build_trials_scatter_dict(trials: list[dict[str, Any]]) -> dict[str, Any]:
    """Build a dark-theme Plotly scatter figure dict for optimization trials."""
    if not trials:
        return go.Figure().update_layout(template="plotly_dark").to_dict()
    xs = [row.get("trial_index", idx) for idx, row in enumerate(trials)]
    ys = [row.get("objective_score", row.get("final_score", 0.0)) for row in trials]
    promoted = [bool(row.get("promoted", False)) for row in trials]
    colors = ["#2dd4bf" if p else "#64748b" for p in promoted]
    fig = go.Figure(
        data=[
            go.Scatter(
                x=xs,
                y=ys,
                mode="markers",
                marker=dict(color=colors, size=9),
                name="Trials",
            )
        ]
    )
    fig.update_layout(
        template="plotly_dark",
        xaxis_title="Trial Index",
        yaxis_title="Objective Score",
        margin=dict(l=40, r=20, t=30, b=40),
    )
    return fig.to_dict()


__all__ = [
    "RunArtifacts",
    "build_trade_viewer_url",
    "build_trials_scatter_dict",
    "load_run_artifacts",
]
