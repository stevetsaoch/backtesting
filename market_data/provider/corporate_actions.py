from __future__ import annotations

import datetime
from collections import defaultdict
from collections.abc import Sequence
from typing import Protocol

from market_data.schemas import CorporateActionFields


class CorporateActionsReader(Protocol):
    def get_by_symbols_in_range(
        self,
        symbols: Sequence[str],
        start_date: datetime.date,
        end_date: datetime.date,
        action_types: Sequence[str] | None = None,
    ) -> list[CorporateActionFields]: ...


class CorporateActionIndex:
    """Read-only helper for querying corporate actions across symbol windows."""

    def __init__(self, repository: CorporateActionsReader) -> None:
        self._repo = repository

    def get_in_window(
        self,
        symbols: Sequence[str],
        start_date: datetime.date,
        end_date: datetime.date,
        *,
        action_types: Sequence[str] | None = None,
    ) -> dict[str, list[CorporateActionFields]]:
        """Return ``{symbol: [CorporateActionFields, ...]}`` for actions inside ``[start_date, end_date]``."""
        if not symbols:
            return {}
        rows = self._repo.get_by_symbols_in_range(
            symbols=symbols,
            start_date=start_date,
            end_date=end_date,
            action_types=action_types,
        )
        grouped: dict[str, list[CorporateActionFields]] = defaultdict(list)
        for row in rows:
            grouped[row.symbol].append(row)
        return dict(grouped)

    def get_symbols_with_actions(
        self,
        symbols: Sequence[str],
        start_date: datetime.date,
        end_date: datetime.date,
        *,
        action_types: Sequence[str] | None = None,
    ) -> set[str]:
        """Return the subset of ``symbols`` that have at least one matching action in the window."""
        return set(
            self.get_in_window(
                symbols=symbols,
                start_date=start_date,
                end_date=end_date,
                action_types=action_types,
            ).keys()
        )
