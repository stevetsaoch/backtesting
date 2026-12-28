from dataclasses import dataclass, field
from pydantic import BaseModel, field_validator
from schemas import Operator, SweepConfig, normalize_bar_spec_requirement


@dataclass(frozen=True)
class IndicatorFieldConfig:
    name: str
    field_name: str
    field_type: str
    depends_on: tuple[str, ...]
    bar_spec_requirement: str
    params: dict | None = field(default=None)
    operator: Operator | None = field(default=None)
    threshold: float | None = field(default=None)
    bar_buffer_size: int | None = field(default=None)


class IndicatorFieldPreset(BaseModel):
    name: str
    field_name: str
    field_type: str
    threshold: float | None = None
    bar_buffer_size: int | None = None
    bar_spec_requirement: str
    depends_on: list[str] | None = None
    params: dict | None = None
    operator: str | None = None
    sweep: SweepConfig | list[SweepConfig] | None = None

    @field_validator("bar_spec_requirement")
    @classmethod
    def _normalize_bar_spec(cls, v: str) -> str:
        return normalize_bar_spec_requirement(v)


# indicator
@dataclass(frozen=True)
class IndicatorMeta:
    """
    Meta data class share to Actor and Strategy to build and register indicator
    """

    name: str
    indicator_name: str
    field_configs: list[IndicatorFieldConfig]


class IndicatorMetaPreset(BaseModel):
    name: str
    indicator_name: str
    field_configs: list[str]
