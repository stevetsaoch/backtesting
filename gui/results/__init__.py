"""Unified ``/results`` leaderboard, tearsheet viewer, and deep-link helpers."""

from gui.results.leaderboard import (
    RunArtifacts,
    build_trade_viewer_url,
    build_trials_scatter_dict,
    load_run_artifacts,
)
from gui.results.page import register_results_page

__all__ = [
    "RunArtifacts",
    "build_trade_viewer_url",
    "build_trials_scatter_dict",
    "load_run_artifacts",
    "register_results_page",
]
