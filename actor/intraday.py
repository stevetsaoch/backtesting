from __future__ import annotations

from collections.abc import Callable
from typing import Any

from actor.base import BaseCustomActor, BaseCustomActorConfig
from market_data.provider.calendar import utc_to_ny_time
from watchlist.interfaces import ORBWatchlistManagerInterface


class ConsolidationAndBreakoutIndicatorManageActorConfig(
    BaseCustomActorConfig, frozen=True
):
    pass


class ConsolidationAndBreakoutIndicatorManageActor(
    BaseCustomActor[ORBWatchlistManagerInterface]
):
    def _post_on_bar(self, event: Any) -> None:
        """Execute after each round of ``on_bar`` completes."""
        if self._current_session_datetime is None:
            return
        self._watchlist_manager.update(
            utc_to_ny_time(self._current_session_datetime)
        )

    def _register_daily_reset(self, callback: Callable[[], None]) -> None:
        self._reset_callbacks.append(callback)

    def _daily_reset(self, event: Any) -> None:
        for cb in self._reset_callbacks:
            cb()
        self._current_session_datetime = None

    def on_stop(self) -> None:
        pass
