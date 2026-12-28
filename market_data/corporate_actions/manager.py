from __future__ import annotations

import argparse
import datetime
from typing import Any
from uuid import UUID

from alpaca.data.historical.corporate_actions import CorporateActionsClient
from alpaca.data.requests import CorporateActionsRequest
from loguru import logger

from config import ALPACA_CONFIG, DATA_AUDIT_CONFIG, POSTGRES_CONFIG
from market_data.corporate_actions.repository import CorporateActionsRepository
from market_data.rate_limiter import AlpacaRateLimiter
from market_data.db import DatabasePool, init_schema
from market_data.schemas import CorporateActionFields, CorporateActionsSyncResult

DEFAULT_CORPORATE_ACTIONS_START = datetime.date(2016, 1, 1)
_SYMBOL_KEYS = (
    "symbol",
    "old_symbol",
    "source_symbol",
    "acquiree_symbol",
    "acquirer_symbol",
    "new_symbol",
)
_CUSIP_KEYS = (
    "cusip",
    "old_cusip",
    "source_cusip",
    "acquiree_cusip",
    "acquirer_cusip",
    "new_cusip",
)


def _parse_date(val: Any) -> datetime.date | None:
    if val is None or val == "":
        return None
    if isinstance(val, datetime.datetime):
        return val.date()
    if isinstance(val, datetime.date):
        return val
    return datetime.date.fromisoformat(str(val)[:10])


def _first_str(data: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for k in keys:
        v = data.get(k)
        if v is not None and str(v).strip() != "":
            return str(v).strip()
    return None


def _extract_all_symbols(data: dict[str, Any]) -> list[str]:
    """Extract all unique non-empty symbol values from 'symbol' and '*_symbol' keys."""
    found: set[str] = set()
    for k, v in data.items():
        if (k == "symbol" or k.endswith("_symbol")) and v is not None:
            s = str(v).strip()
            if s:
                found.add(s)
    return sorted(found)


def parse_corporate_action_items(
    action_type: str,
    item: Any,
    *,
    now_naive: datetime.datetime,
) -> list[CorporateActionFields]:
    """Expand one Alpaca corporate action into 1 row per involved symbol."""
    data = item if isinstance(item, dict) else item.model_dump(mode="json")
    raw_id = data["id"]
    action_id = raw_id if isinstance(raw_id, UUID) else UUID(str(raw_id))
    ca_type = str(data.get("corporate_action_type") or action_type)
    cusip = _first_str(data, _CUSIP_KEYS)

    all_symbols = _extract_all_symbols(data)
    if not all_symbols:
        fallback = _first_str(data, _SYMBOL_KEYS) or cusip or ""
        all_symbols = [fallback]

    return [
        CorporateActionFields(
            id=action_id,
            symbol=sym,
            corporate_action_type=ca_type,
            cusip=cusip,
            process_date=_parse_date(data.get("process_date")),
            ex_date=_parse_date(data.get("ex_date")),
            effective_date=_parse_date(data.get("effective_date")),
            record_date=_parse_date(data.get("record_date")),
            payable_date=_parse_date(data.get("payable_date")),
            payload=dict(data),
            created_at=now_naive,
            edited_at=None,
        )
        for sym in all_symbols
    ]


def parse_corporate_action_item(
    action_type: str,
    item: Any,
    *,
    now_naive: datetime.datetime,
) -> CorporateActionFields:
    """Return the first parsed CorporateActionFields (for single-symbol callers)."""
    return parse_corporate_action_items(action_type, item, now_naive=now_naive)[0]


def _extract_raw_groups(raw: Any) -> dict[str, list[Any]]:
    """Normalize both raw_data=True dicts and CorporateActionsSet models to {type: [items]}."""
    if isinstance(raw, dict):
        inner = raw.get("corporate_actions", raw)
        if isinstance(inner, dict):
            return {
                str(k): list(v)
                for k, v in inner.items()
                if isinstance(v, list)
            }
        return {}
    data_attr = getattr(raw, "data", None)
    if isinstance(data_attr, dict):
        return {
            str(k): list(v)
            for k, v in data_attr.items()
            if isinstance(v, list)
        }
    return {}


class CorporateActionsManager:
    """Fetches corporate actions from Alpaca and persists them to Postgres."""

    def __init__(
        self,
        client: CorporateActionsClient,
        repository: CorporateActionsRepository,
        rate_limiter: AlpacaRateLimiter | None = None,
    ) -> None:
        self._client = client
        self._repository = repository
        self._rate_limiter = rate_limiter or AlpacaRateLimiter(
            requests_per_minute=DATA_AUDIT_CONFIG.requests_per_minute,
            burst=DATA_AUDIT_CONFIG.rate_limit_burst,
            safety_buffer=DATA_AUDIT_CONFIG.rate_limit_safety_buffer,
        )
        session = getattr(client, "_session", None)
        if session is not None:
            self._rate_limiter.attach_to_session(session)

    def sync(
        self,
        *,
        start_date: datetime.date | None = None,
        end_date: datetime.date | None = None,
        lookback_days: int = 7,
        chunk_days: int = 90,
        full_backfill: bool = False,
    ) -> CorporateActionsSyncResult:
        eff_end = (
            end_date
            if end_date is not None
            else datetime.datetime.now(datetime.timezone.utc).date()
        )
        if start_date is not None:
            eff_start = start_date
        elif full_backfill:
            eff_start = DEFAULT_CORPORATE_ACTIONS_START
        else:
            max_date = self._repository.get_max_process_date()
            if max_date is not None:
                eff_start = max(
                    DEFAULT_CORPORATE_ACTIONS_START,
                    max_date - datetime.timedelta(days=lookback_days),
                )
            else:
                eff_start = DEFAULT_CORPORATE_ACTIONS_START

        now_naive = datetime.datetime.now()
        total_fetched = 0
        total_inserted = 0
        total_updated = 0
        total_unchanged = 0

        cur = eff_start
        while cur <= eff_end:
            chunk_end = min(cur + datetime.timedelta(days=max(chunk_days, 1) - 1), eff_end)
            if not self._rate_limiter.session_attached:
                self._rate_limiter.acquire()

            raw = self._client.get_corporate_actions(
                CorporateActionsRequest(start=cur, end=chunk_end, limit=None)
            )
            groups = _extract_raw_groups(raw)
            deduped: dict[tuple[UUID, str], CorporateActionFields] = {}
            for action_type, items in groups.items():
                for item in items:
                    for rec in parse_corporate_action_items(
                        action_type,
                        item,
                        now_naive=now_naive,
                    ):
                        deduped[(rec.id, rec.symbol)] = rec

            if deduped:
                res = self._repository.upsert_many(
                    list(deduped.values()),
                    start_date=cur,
                    end_date=chunk_end,
                )
                total_fetched += res.total_fetched
                total_inserted += res.inserted
                total_updated += res.updated
                total_unchanged += res.unchanged

            cur = chunk_end + datetime.timedelta(days=1)

        summary = CorporateActionsSyncResult(
            start_date=eff_start,
            end_date=eff_end,
            total_fetched=total_fetched,
            inserted=total_inserted,
            updated=total_updated,
            unchanged=total_unchanged,
        )
        logger.info(
            "Corporate actions sync complete ({}..{}): fetched={}, inserted={}, updated={}, unchanged={}",
            eff_start,
            eff_end,
            summary.total_fetched,
            summary.inserted,
            summary.updated,
            summary.unchanged,
        )
        return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sync Alpaca corporate actions into Postgres market_data.corporate_actions."
    )
    parser.add_argument("--start-date", help="Start date (YYYY-MM-DD).")
    parser.add_argument("--end-date", help="End date (YYYY-MM-DD).")
    parser.add_argument(
        "--full-backfill",
        action="store_true",
        help="Backfill from 2016-01-01 ignoring existing max(process_date).",
    )
    args = parser.parse_args(argv)

    with DatabasePool(POSTGRES_CONFIG) as pool:
        init_schema(pool)
        client = CorporateActionsClient(
            api_key=ALPACA_CONFIG.api_key,
            secret_key=ALPACA_CONFIG.secret_key,
            raw_data=True,
        )
        mgr = CorporateActionsManager(
            client=client,
            repository=CorporateActionsRepository(pool),
        )
        res = mgr.sync(
            start_date=(
                datetime.date.fromisoformat(args.start_date)
                if args.start_date
                else None
            ),
            end_date=(
                datetime.date.fromisoformat(args.end_date) if args.end_date else None
            ),
            full_backfill=args.full_backfill,
        )
        print(res.model_dump_json(indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
