"""Input contract for 街扫刷盘更换窗口."""
from pydantic import BaseModel, ConfigDict, Field


SLUG = 'yangyang-street-sweeper-cart'
TITLE = '街扫刷盘更换窗口'
METHOD = '代价敏感回归树'
TEAM = '云坂街巷清扫站的刷盘备件岗'
WORKFLOW = '窄巷刷盘的耗损随铺装、接触压力和湿沙比例变化，沿用统一里程窗口使高磨损线路更常错过车库预留，刷毛提前替换也浪费备件。'
DOWNSTREAM = '向车库交接剩余刷盘寿命、预留停车窗口和高代价线路的证据。'
RESOURCE = 'brush-wear-shifts'
SAMPLE_FILE = 'sweeper-brush-tickets-08.csv'
MIN_ROWS = 35


PRIMARY_OUTPUT = 'replacement_window_km'


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    grit_pct: float = Field(ge=0, le=100)
    contact_kpa: float = Field(ge=0, le=80)
    cobbled_pct: float = Field(ge=0, le=100)
    remaining_km: float = Field(ge=0, le=900)
    service_cost: float = Field(ge=1, le=8)
    observed: int = Field(ge=0, le=1)
    # Recording provenance for the sand-ratio table. A recording period is one
    # source of table readings, so every row in a period shares one ``gear``.
    # Leave ``gear`` null on a period whose gear was lost and must be enumerated.
    segment: str | None = Field(default=None, min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    period: str | None = Field(default=None, min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    gear: int | None = Field(default=None, ge=0, le=1)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    tree_depth: int = Field(5, ge=2, le=8)


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    return rows
