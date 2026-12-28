from abc import ABC, abstractmethod

from nautilus_trader.model.enums import PositionSide, OrderSide
from nautilus_trader.model import Position, InstrumentId, ClientOrderId
from nautilus_trader.model.orders import Order

from trading_rule.schemas import TradingRule
from market_data.provider.calendar import NY_TZ, TradingCalendarService, utc_to_ny_time
from trading_signal.signal import BaseSignal
from trading_signal.manager import SignalManager
from protocols.provider import ClockProvider, CacheInfoProvider
from event.manager import EventManager
from event.schemas import (
    EventType,
    ExitSignalTriggeredPayload,
    ForcedCloseTriggeredPayload,
)


class PositionEvaluator(ABC):
    """
    Monitoring on position to decide whether submit an order to close the position base on signal
    """

    def __init__(
        self,
        trading_rule: TradingRule,
        signal_manager: SignalManager,
        cache_info_provider: CacheInfoProvider,
        clock_provider: ClockProvider,
        event_manager: EventManager,
        calendar_service: TradingCalendarService | None = None,
    ):
        self._event_manager: EventManager = event_manager
        self._signal_manager: SignalManager = signal_manager
        self._cache_info_provider: CacheInfoProvider = cache_info_provider
        self._trading_rule: TradingRule = trading_rule
        self._clock_provider = clock_provider
        self._calendar_service = calendar_service
        self._is_forced_close_triggered: bool = False
        self._is_exit_signal_triggered: bool = False
        self._client_order_ids: list[ClientOrderId] = []

    @property
    @abstractmethod
    def client_order_ids(self) -> list[ClientOrderId]: ...

    @property
    @abstractmethod
    def is_exit_signal_triggered(self) -> bool: ...

    @property
    @abstractmethod
    def is_forced_close_triggered(self) -> bool: ...

    @abstractmethod
    def evaluate_forced_close_triggered(self) -> bool: ...

    @abstractmethod
    def evaluate_exit_signal_triggered(self) -> bool: ...

    @abstractmethod
    def reset(self) -> None: ...

    @abstractmethod
    def _get_open_positions(self) -> list[Position]: ...

    @abstractmethod
    def _get_open_orders(self) -> list[Order]: ...

    @abstractmethod
    def _get_exit_signals(
        self, client_order_id: ClientOrderId
    ) -> list[BaseSignal] | None: ...

    @abstractmethod
    def _get_signals(self, instrument_id: InstrumentId) -> list[BaseSignal] | None: ...

    @abstractmethod
    def _check_forced_close_time_trigger(self) -> bool: ...


class ORBPositionEvaluator(PositionEvaluator):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._position_side = PositionSide.LONG
        self._order_side = OrderSide.BUY

    @property
    def client_order_ids(self):
        return self._client_order_ids

    @property
    def is_forced_close_triggered(self) -> bool:
        return self._is_forced_close_triggered

    @property
    def is_exit_signal_triggered(self) -> bool:
        return self._is_exit_signal_triggered

    def evaluate_forced_close_triggered(self) -> bool:
        if self._check_forced_close_time_trigger():
            self._is_forced_close_triggered = True
            for oop in self._get_open_positions():
                if oop.opening_order_id not in self._client_order_ids:
                    self._client_order_ids.append(oop.opening_order_id)
        # event
        if self._is_forced_close_triggered:
            ts = self._clock_provider.utc_now().replace(tzinfo=None)
            self._event_manager.emit(
                event_type=EventType.FORCED_CLOSE_TRIGGERED,
                timestamp_utc=ts,
                bar_timestamp_utc=ts,
                payload=ForcedCloseTriggeredPayload(
                    reason="eod_time",
                    canceled_order_ids=[
                        str(o.client_order_id) for o in self._get_open_orders()
                    ],
                    closed_opening_order_ids=[str(cid) for cid in self._client_order_ids],
                ),
            )
        return self._is_forced_close_triggered

    def evaluate_exit_signal_triggered(self) -> bool:
        open_positions = self._get_open_positions()
        ts = self._clock_provider.utc_now().replace(tzinfo=None)

        for p in open_positions:
            sigs = self._get_exit_signals(p.opening_order_id)
            if sigs is None:
                continue

            for s in sigs:
                if not s.is_exit_signal:
                    continue
                if s.signal:
                    self._event_manager.emit(
                        event_type=EventType.EXIT_SIGNAL_TRIGGERED,
                        timestamp_utc=ts,
                        bar_timestamp_utc=ts,
                        symbol=str(p.instrument_id),
                        position_id=str(p.id),
                        client_order_id=str(p.opening_order_id),
                        payload=ExitSignalTriggeredPayload(
                            signal_name=s.name,
                            opening_order_id=str(p.opening_order_id),
                            metrics=(
                                s.metric
                                if isinstance(s.metric, dict)
                                else {"value": s.metric}
                            ),
                        ),
                    )
                    if p.opening_order_id not in self._client_order_ids:
                        self._client_order_ids.append(p.opening_order_id)

        if len(self._client_order_ids) > 0:
            self._is_exit_signal_triggered = True

        return self._is_exit_signal_triggered

    def reset(self):
        self._is_forced_close_triggered: bool = False
        self._is_exit_signal_triggered: bool = False
        self._client_order_ids: list[ClientOrderId] = []

    def _get_open_positions(self):
        return self._cache_info_provider.positions_open(side=self._position_side)

    def _get_open_orders(self):
        orders_inflight = self._cache_info_provider.orders_inflight(
            side=self._order_side
        )
        orders_open = self._cache_info_provider.orders_open(side=self._order_side)
        return orders_inflight + orders_open

    def _get_signals(self, instrument_id: InstrumentId):
        entry = self._signal_manager.entry_signal_map.get(instrument_id)
        return entry.signals if entry is not None else None

    def _get_exit_signals(self, client_order_id: ClientOrderId):
        exit_entry = self._signal_manager.exit_signal_map.get(client_order_id)
        return exit_entry.signals if exit_entry is not None else None

    def _check_forced_close_time_trigger(self) -> bool:
        utc_now = self._clock_provider.utc_now()
        now_et = utc_to_ny_time(utc_now)
        forced_close_et = self._trading_rule.session_rule.forced_close_at
        if self._calendar_service is not None:
            ny_date = utc_now.astimezone(NY_TZ).date()
            session = self._calendar_service.get_session_bounds_utc(ny_date)
            if session is not None and session.close_et.time() < forced_close_et:
                forced_close_et = session.close_et.time()
        return now_et >= forced_close_et
