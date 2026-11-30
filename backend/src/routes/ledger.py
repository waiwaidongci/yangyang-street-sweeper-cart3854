from uuid import UUID

from fastapi import APIRouter, Depends

from src.cache import write_allowed
from src.enums import Role
from src.errors import Problem
from src.principal import current_user, require
from src.schemas.ledger import CalibrationInput, CalibrationItem, ClaimInput, ClaimItem, LedgerView
from src.services import ledger


router = APIRouter(prefix="/runs/{run_id}", tags=["Gear ledger"])


@router.get("/ledger", response_model=LedgerView)
def read_ledger(run_id: UUID, _user=Depends(current_user)):
    """Current claim and hold decisions after every posted calibration and claim."""
    return ledger.view(run_id)


@router.post("/calibrations", response_model=CalibrationItem, status_code=201)
def record_calibration(run_id: UUID, data: CalibrationInput, user=Depends(require(Role.REVIEWER))):
    if not write_allowed(f"calibration:{user['id']}", 20):
        raise Problem(429, "calibration_limited", "Calibration quota reached.")
    return ledger.record_calibration(run_id, user["id"], data.period, data.gear)


@router.post("/claims", response_model=ClaimItem, status_code=201)
def claim_bay(run_id: UUID, data: ClaimInput, user=Depends(require(Role.ANALYST))):
    if not write_allowed(f"claim:{user['id']}", 60):
        raise Problem(429, "claim_limited", "Claim quota reached.")
    return ledger.claim(run_id, user["id"], data.observation_id)
