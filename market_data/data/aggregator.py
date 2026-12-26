import datetime
import polars
import pyarrow
import pandas as pd
from pathlib import Path
from market_data.schemas import MarketSession, AggregatedDataRawMonthlyFields
from util import PydanticModelPandasDataframeTransformer


class BarAggregator:
    pass


class DailySummaryAggregator:
    pass


class MonthlySummaryAggregator:
    def __init__(self, root_directory: Path, file_name: str, index_file_name: str):
        self._root_directory = root_directory
        self._file_name = file_name
        self._file_path = self._root_directory / self._file_name
        if not self._file_path.exists():
            ppt = PydanticModelPandasDataframeTransformer()
            e_frame = ppt.to_frame(models=[], model=AggregatedDataRawMonthlyFields)
            e_frame.to_parquet(
                path=self._file_path,
                engine="pyarrow",
                compression="snappy",
                index=False,
            )

        self._index_file_name = index_file_name
        self._index_file_path = self._root_directory / self._index_file_name

    def upsert(
        self,
        symbol: str,
        year: str,
        month: str,
        session: MarketSession,
        forced: bool = False,
    ):

        result = pyarrow.parquet.read_table(
            self._file_path,
            filters=(
                (pyarrow.dataset.field("symbol") == symbol)
                & (pyarrow.dataset.field("year") == year)
                & (pyarrow.dataset.field("month") == month)
                & (pyarrow.dataset.field("session") == session)
            ),
        ).to_pylist()
        if result:
            if not forced:
                print("record exists, forced upsert not excuted")
                return

        # read index file
        index_result = pyarrow.parquet.read_table(
            self._index_file_path,
            filters=(
                (pyarrow.dataset.field("symbol") == symbol)
                & (pyarrow.dataset.field("year") == year)
                & (pyarrow.dataset.field("month") == month)
            ),
        ).to_pylist()

        for index in index_result:
            df = self._summarize(session=session, file_path=index["file_path"])
            r = AggregatedDataRawMonthlyFields(
                symbol=symbol,
                year=year,
                month=month,
                started_at=index["started_at"],
                ended_at=index["ended_at"],
                session=session,
                highest_price=df["highest_price"].max(),
                lowest_price=df["lowest_price"].min(),
                trading_volume=df["trading_volume"].sum(),
                avg_trading_volume=df["trading_volume"].mean(),
                trading_value=df["trading_value"].sum(),
                avg_trading_value=df["trading_value"].mean(),
            )
            df_old = pd.read_parquet(self._file_path)
            df_new = pd.DataFrame([r.model_dump()])
            df_final = pd.concat([df_old, df_new], ignore_index=True).drop_duplicates(
                subset=["symbol", "year", "month", "session"], keep="last"
            )

            df_final.to_parquet(self._file_path, index=False)

    def _summarize(self, session: MarketSession, file_path: str):
        if session == MarketSession.RTH:

            adtv_lf = (
                polars.scan_parquet(file_path)
                .with_columns(
                    polars.col("timestamp")
                    .dt.replace_time_zone("UTC")
                    .dt.convert_time_zone("America/New_York")
                    .alias("ts_et")
                )
                .filter(
                    polars.col("ts_et").dt.time() >= datetime.time(9, 30),
                    polars.col("ts_et").dt.time() < datetime.time(16, 0),
                )
                .with_columns(
                    [
                        polars.col("ts_et").dt.date().alias("et_date"),
                        (
                            ((polars.col("high") + polars.col("low")) / 2)
                            * polars.col("volume")
                        ).alias("trading_value"),
                    ]
                )
                .group_by("et_date")
                .agg(
                    polars.sum("volume").alias("trading_volume"),
                    polars.sum("trading_value").alias("trading_value"),
                    polars.max("high").alias("highest_price"),
                    polars.max("low").alias("lowest_price"),
                )
                .sort("et_date")
            )

            df = adtv_lf.collect()
            return df
