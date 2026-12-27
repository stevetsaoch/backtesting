"""Pydantic DTOs for the NiceGUI + Plotly viewer."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

UNIT_LABELS = {
    "MINUTE": "m",
    "HOUR": "h",
    "DAY": "d",
}

FilterOperator = Literal[">", ">=", "<", "<=", "==", "!="]


class BarTypeRef(BaseModel):
    bar_type_str: str
    instrument_id: str
    symbol: str
    venue: str
    step: int
    unit: str

    @property
    def timeframe_label(self) -> str:
        suffix = UNIT_LABELS.get(self.unit, self.unit.lower())
        return f"{self.step}{suffix}"

    @property
    def bar_spec_requirement(self) -> str:
        return f"{self.step}-{self.unit}"


class CandlePoint(BaseModel):
    ts_ns: int
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float


class IndicatorSeries(BaseModel):
    name: str
    label: str = ""
    pane: Literal["main", "sub"]
    timestamps: list[datetime] = Field(default_factory=list)
    values: list[float] = Field(default_factory=list)
    color: str = "#f5b041"
    unit: str = ""


class FilterRule(BaseModel):
    field: str
    operator: FilterOperator
    threshold: float
    enabled: bool = True


class FilterSummary(BaseModel):
    total_bars: int = 0
    matched_bars: int = 0
    matched_timestamps: list[datetime] = Field(default_factory=list)
    matched_mask: list[bool] = Field(default_factory=list)
    highlight_prices: list[float] = Field(default_factory=list)
    rules_applied: list[FilterRule] = Field(default_factory=list)
