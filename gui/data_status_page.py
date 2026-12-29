"""Thin facade exporting the /data (Assets & Data File Status) page."""

from gui.data_status.page import register_data_status_page
from gui.data_status.state import DataStatusState

__all__ = [
    "DataStatusState",
    "register_data_status_page",
]
