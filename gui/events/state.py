"""Centralized in-memory state for the /events dashboard page."""

from __future__ import annotations

from gui.events.filters import filter_event_rows, filter_order_summaries
from gui.models import (
    EventRow,
    EventsSummary,
    FunnelTotals,
    MissionRef,
    OrderSummary,
    TraceFilter,
    TradePositionSpan,
)
from gui.settings import GuiSettings


class EventsState:
    """Centralized in-memory state for the /events dashboard page."""

    def __init__(self, settings: GuiSettings) -> None:
        self.events_dir: str = str(settings.events_dir) if settings.events_dir else ""
        self.missions: list[MissionRef] = []
        self.selected_preset: str | None = None
        self.selected_run_id: str | None = None
        self.selected_mission_id: str | None = None

        self.all_rows: list[EventRow] = []
        self.rows_by_seq: dict[int, EventRow] = {}
        self.filtered_rows: list[EventRow] = []
        self.summary: EventsSummary = EventsSummary()
        self.funnel: FunnelTotals = FunnelTotals()
        self.symbols: list[str] = []
        self.dates_et: list[str] = []

        self.selected_event_types: list[str] = []
        self.selected_symbol: str | None = None
        self.selected_date_et: str | None = None
        self.search_query: str = ""
        self.trace_filter: TraceFilter | None = None

        self.all_orders: list[OrderSummary] = []
        self.orders_by_id: dict[str, OrderSummary] = {}
        self.orders_by_trade: dict[str, list[OrderSummary]] = {}
        self.positions_by_trade: dict[str, list[TradePositionSpan]] = {}
        self.filtered_orders: list[OrderSummary] = []
        self.order_symbol: str | None = None
        self.order_role: str | None = None
        self.order_status: str | None = None
        self.order_side: str | None = None
        self.order_search: str = ""
        self.selected_order_id: str | None = None
        self.show_trade_group: bool = False

        self.is_loading: bool = False
        self.load_generation: int = 0
        self.scan_generation: int = 0

    def preset_options(self) -> list[str]:
        return sorted({m.preset for m in self.missions})

    def run_options(self) -> list[str]:
        if not self.selected_preset:
            return []
        return sorted({m.run_id for m in self.missions if m.preset == self.selected_preset})

    def mission_options(self) -> list[str]:
        if not self.selected_preset or not self.selected_run_id:
            return []
        return sorted(
            {
                m.mission_id
                for m in self.missions
                if m.preset == self.selected_preset and m.run_id == self.selected_run_id
            }
        )

    def current_mission(self) -> MissionRef | None:
        if not (self.selected_preset and self.selected_run_id and self.selected_mission_id):
            return None
        for m in self.missions:
            if (
                m.preset == self.selected_preset
                and m.run_id == self.selected_run_id
                and m.mission_id == self.selected_mission_id
            ):
                return m
        return None

    def clear_mission_data(self) -> None:
        self.all_rows = []
        self.rows_by_seq = {}
        self.filtered_rows = []
        self.summary = EventsSummary()
        self.funnel = FunnelTotals()
        self.symbols = []
        self.dates_et = []
        self.selected_event_types = []
        self.selected_symbol = None
        self.selected_date_et = None
        self.search_query = ""
        self.trace_filter = None
        self.all_orders = []
        self.orders_by_id = {}
        self.orders_by_trade = {}
        self.positions_by_trade = {}
        self.filtered_orders = []
        self.order_symbol = None
        self.order_role = None
        self.order_status = None
        self.order_side = None
        self.order_search = ""
        self.selected_order_id = None
        self.show_trade_group = False

    def apply_filters(self) -> list[EventRow]:
        self.filtered_rows = filter_event_rows(
            self.all_rows,
            event_types=self.selected_event_types or None,
            symbol=self.selected_symbol,
            date_et=self.selected_date_et,
            search_query=self.search_query,
            trace=self.trace_filter,
        )
        return self.filtered_rows

    def apply_order_filters(self) -> list[OrderSummary]:
        self.filtered_orders = filter_order_summaries(
            self.all_orders,
            symbol=self.order_symbol,
            role=self.order_role,
            status=self.order_status,
            side=self.order_side,
            search_query=self.order_search,
        )
        return self.filtered_orders
