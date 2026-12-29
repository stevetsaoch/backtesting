"""NiceGUI /events dashboard page facade."""

from __future__ import annotations

from gui.events.page import register_events_page
from gui.events.state import EventsState
from gui.events.tables import (
    LIFETIME_STEP_COLUMNS,
    ORDER_TABLE_COLUMNS,
    ROWS_PER_PAGE_OPTIONS,
    TABLE_COLUMNS,
    grouped_event_type_options as _grouped_event_type_options,
    order_steps_to_table_dicts as _order_steps_to_table_dicts,
    orders_to_table_dicts as _orders_to_table_dicts,
    rows_to_table_dicts as _rows_to_table_dicts,
)

__all__ = [
    "EventsState",
    "LIFETIME_STEP_COLUMNS",
    "ORDER_TABLE_COLUMNS",
    "ROWS_PER_PAGE_OPTIONS",
    "TABLE_COLUMNS",
    "_grouped_event_type_options",
    "_order_steps_to_table_dicts",
    "_orders_to_table_dicts",
    "_rows_to_table_dicts",
    "register_events_page",
]
