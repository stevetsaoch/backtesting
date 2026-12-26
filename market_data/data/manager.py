import time
import datetime
import pandas as pd
from pathlib import Path
from pydantic import BaseModel

from alpaca.data.enums import Adjustment, DataFeed
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame

from market_data.schemas import (
    IndexFields,
    AggregatedDataRawDailyFields,
    AggregatedDataRawMonthlyFields,
)
from util import PydanticModelPandasDataframeTransformer


class DataManager:
    def __init__(
        self,
        client: StockHistoricalDataClient,
        root_directory: Path,
        aggregated_data_daily_file_name: str,
        aggregated_data_monthly_file_name: str,
        index_file_name: str,
        model_frame_transformer: PydanticModelPandasDataframeTransformer,
    ):
        self._client = client
        self._root_directory = root_directory
        self._model_frame_transformer = model_frame_transformer
        self._aggregated_data_daily_file_name = aggregated_data_daily_file_name
        self._aggregated_data_daily_file = self._load_file(
            path=self._root_directory / aggregated_data_daily_file_name,
            model=AggregatedDataRawDailyFields,
        )
        self._aggregated_data_monthly_file_name = aggregated_data_monthly_file_name
        self._aggregated_data_monthly_file = self._load_file(
            path=self._root_directory / aggregated_data_monthly_file_name,
            model=AggregatedDataRawMonthlyFields,
        )
        self._index_file_name = index_file_name
        self._index_file = self._load_file(
            path=self._root_directory / index_file_name, model=IndexFields
        )
        #
        self._pause_seconds = 0.3
        self._root_directory.mkdir(parents=True, exist_ok=True)

    def download_and_save_raw_bars(
        self,
        symbol: str,
        started_at: datetime.datetime,
        ended_at: datetime.datetime,
        timeframe: TimeFrame,
        feed: DataFeed,
        adjustment: Adjustment = Adjustment.RAW,
    ):
        raw_bar_root = self._root_directory / symbol / str(timeframe)
        raw_bar_root.mkdir(parents=True, exist_ok=True)

        month_pairs = self._split_by_month(started_at=started_at, ended_at=ended_at)
        index_list = []
        for mp in month_pairs:
            _started_at = mp[0].replace(tzinfo=None)
            _ended_at = mp[1].replace(tzinfo=None)
            file_name = f"{_started_at.isoformat(sep='_', timespec='seconds')}|{_ended_at.isoformat(sep='_', timespec='seconds')}.parquet"
            print(f"working on {symbol} {file_name}")
            df = self._fetch_bars(
                symbol=symbol,
                started_at=_started_at,
                ended_at=_ended_at,
                timeframe=timeframe,
                adjustment=adjustment,
                feed=feed,
            )
            if df.empty:
                continue

            year = _started_at.year
            month = _started_at.month
            mask = (
                (self._index_file["symbol"] == symbol)
                & (self._index_file["timeframe"] == str(timeframe))
                & (self._index_file["year"] == str(year))
                & (self._index_file["month"] == str(month))
            )
            result = self._index_file[mask]
            file_path = raw_bar_root / file_name
            index = IndexFields(
                year=str(year),
                month=str(month),
                symbol=symbol,
                timeframe=str(timeframe),
                started_at=_started_at,
                ended_at=_ended_at,
                file_path=str(file_path),
            )
            if result.empty:
                index_list.append(index)
                df.to_parquet(
                    path=raw_bar_root / file_name,
                    engine="pyarrow",
                    compression="snappy",
                    index=False,
                )
            elif len(result) > 1:
                print(f"duplicate index rows for {symbol} {timeframe} {year}-{month}")
                continue

            else:
                row = result.iloc[0]
                if row["started_at"] > _started_at and row["ended_at"] == _ended_at:
                    self._index_file.loc[mask, ["started_at", "file_path"]] = [
                        _started_at,
                        str(file_path),
                    ]
                    cur_file_path = Path(row["file_path"])
                    cur_file_path.unlink(missing_ok=True)
                    df.to_parquet(
                        path=raw_bar_root / file_name,
                        engine="pyarrow",
                        compression="snappy",
                        index=False,
                    )
                elif row["started_at"] == _started_at and row["ended_at"] < _ended_at:
                    self._index_file.loc[mask, ["ended_at", "file_path"]] = [
                        _ended_at,
                        str(file_path),
                    ]
                    cur_file_path = Path(row["file_path"])
                    cur_file_path.unlink(missing_ok=True)
                    df.to_parquet(
                        path=raw_bar_root / file_name,
                        engine="pyarrow",
                        compression="snappy",
                        index=False,
                    )
                else:
                    print("no data save")
                    continue

        # update index
        if index_list:
            self._index_file = pd.concat(
                [
                    self._index_file,
                    self._model_frame_transformer.to_frame(
                        index_list, model=IndexFields
                    ),
                ],
                ignore_index=True,
            )

        self._index_file.to_parquet(
            path=self._root_directory / self._index_file_name,
            engine="pyarrow",
            compression="snappy",
            index=False,
        )

    def _load_file(self, path: Path, model: type[BaseModel]) -> pd.DataFrame:
        if not path.is_file():
            df = self._model_frame_transformer.to_frame(models=[], model=model)
            return df

        return pd.read_parquet(path)

    def _fetch_bars(
        self,
        symbol: str,
        started_at: datetime.datetime,
        ended_at: datetime.datetime,
        timeframe: TimeFrame,
        adjustment: Adjustment,
        feed: DataFeed,
    ) -> pd.DataFrame:
        time.sleep(self._pause_seconds)
        request = StockBarsRequest(
            symbol_or_symbols=symbol,
            timeframe=timeframe,
            start=started_at,
            end=ended_at,
            feed=feed,
            adjustment=adjustment,
        )

        df = self._client.get_stock_bars(request).df
        if df.empty:
            return df
        df = self._normalize(df)
        return df

    def _normalize(self, df: pd.DataFrame) -> pd.DataFrame:
        df = df.reset_index()
        df["timestamp"] = pd.to_datetime(df["timestamp"])
        df["timestamp"] = df["timestamp"].dt.tz_localize(None)
        return df.sort_values("timestamp").reset_index(drop=True)

    def _to_utc(self, t: datetime.datetime) -> datetime.datetime:
        """Naive datetimes are treated as UTC (same as alpaca-py); aware ones are converted."""
        if t.tzinfo is None or t.tzinfo.utcoffset(t) is None:
            return t.replace(tzinfo=datetime.timezone.utc)
        return t.astimezone(datetime.timezone.utc)

    def _midnight(self, t: datetime.datetime) -> datetime.datetime:
        return t.replace(hour=0, minute=0, second=0, microsecond=0)

    def _first_of_next_month(self, t: datetime.datetime) -> datetime.datetime:
        first = self._midnight(t).replace(day=1)
        if first.month == 12:
            return first.replace(year=first.year + 1, month=1)
        return first.replace(month=first.month + 1)

    def _split_by_month(
        self,
        started_at: datetime.datetime,
        ended_at: datetime.datetime,
        *,
        not_after: datetime.datetime | None = None,
    ) -> list[tuple[datetime.datetime, datetime.datetime]]:
        """Split [started_at, ended_at] into UTC calendar-month chunks.

        - Everything is computed in UTC; returned datetimes are tz-aware UTC.
        - Every chunk starts at 00:00:00 UTC.
        - Every chunk ends at 00:00:00 UTC of the following day (end is exclusive),
        so the last chunk covers ended_at's whole UTC day.
        - not_after: optional cap for the final end, e.g. now - 20 min for
        Alpaca's free-tier SIP limit.
        """
        start_utc = self._to_utc(started_at)
        end_utc = self._to_utc(ended_at)
        if end_utc < start_utc:
            raise ValueError(f"ended_at ({end_utc}) is before started_at ({start_utc})")

        start = self._midnight(start_utc)
        end = self._midnight(end_utc) + datetime.timedelta(days=1)
        if not_after is not None:
            end = min(end, self._to_utc(not_after))

        chunks: list[tuple[datetime.datetime, datetime.datetime]] = []
        cur = start
        while cur < end:
            nxt = self._first_of_next_month(cur)
            chunks.append((cur, min(nxt, end)))
            cur = nxt
        return chunks
