from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class CalibrationInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    # The recording period the late receipt recalibrated. Every record in that
    # period was read under one gear, so the receipt resolves the whole period.
    period: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    gear: int = Field(ge=0, le=1)


class ClaimInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    observation_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")


class CalibrationItem(BaseModel):
    ledger_id: int
    run_id: str
    period: str
    gear: int


class ClaimItem(BaseModel):
    observation_id: str
    status: Literal["claimed", "held"]
    accepted: bool
    reason: str
    reserve_bay: bool | None
    replacement_window_km: float | None
    basis_models: list[str]
    ledger_id: int


class LedgerRecord(BaseModel):
    id: str
    status: Literal["claimed", "claimable", "held"]
    reason: str
    reserve_bay: bool | None
    replacement_window_km: float | None
    basis_models: list[str]
    eligible: bool
    frozen: bool
    ledger_id: int | None


class LedgerView(BaseModel):
    run_id: str
    gate: dict
    ambiguous: list[str]
    calibrations: list[CalibrationItem]
    summary: dict
    rejections: list[dict]
    records: list[LedgerRecord]
