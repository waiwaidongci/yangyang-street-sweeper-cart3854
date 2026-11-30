"""Calibration receipts and garage bay claims on an approved gear ensemble.

A run whose sand-ratio gears were ambiguous carries an ``ensemble`` of models.
Calibration receipts (校表记录) and claims (领单) are posted to that run's ledger.

Write paths take a per-run advisory lock *before* they read anything, so two
posters are fully serialised: a calibration and a claim that arrive together are
admitted in one order or the other, and each claim is judged against exactly the
receipts already on the ledger at its position. A posted claim is stored with the
decision it was accepted on and read back unchanged.
"""

from src.database import pool
from src.domain import gears
from src.enums import RunState, Verdict
from src.errors import Problem
from src.models import audit, ledger_entries, reviews, runs


def _ensemble(run):
    """The model set a ledger operation judges against, or a conflict explaining why not."""
    if run is None:
        raise Problem(404, "run_missing", "Run was not found.")
    if run["state"] != RunState.SUCCEEDED:
        raise Problem(409, "run_not_complete", "Ledger changes require a successful run.")
    review = run.get("_review")
    if review is None or review["verdict"] != Verdict.APPROVE:
        raise Problem(409, "release_not_approved", "Ledger changes require reviewer approval.")
    ensemble = run["report"].get("ensemble")
    if ensemble is None:
        raise Problem(409, "no_gear_ambiguity", "This run has no ambiguous sand-ratio gears.")
    return ensemble


def _load(conn, run_id):
    run = runs.retrieve(conn, run_id)
    if run is not None:
        run = dict(run)
        run["_review"] = reviews.retrieve(conn, run_id)
    return run


def _events(rows):
    """Turn stored ledger rows into replay events, preserving posting order."""
    events = []
    for row in rows:
        if row["kind"] == "calibration":
            events.append({"type": "calibration", "period": row["period"],
                           "gear": row["gear"], "ledger_id": row["id"]})
            continue
        if row["accepted"]:
            decision = {"status": "claimable", "reason": row["reason"],
                        "reserve_bay": row["reserve_bay"],
                        "replacement_window_km": float(row["replacement_window_km"]),
                        "basis_models": row["basis_models"], "eligible": True}
        else:
            decision = {"status": "held", "reason": row["reason"], "reserve_bay": None,
                        "replacement_window_km": None, "basis_models": [], "eligible": False}
        events.append({"type": "claim", "observation_id": row["observation_id"],
                       "ledger_id": row["id"], "decision": decision})
    return events


def _view(conn, run_id, ensemble):
    rows = ledger_entries.entries(conn, run_id)
    replayed = gears.replay(ensemble, _events(rows))
    return {
        "run_id": str(run_id),
        "gate": ensemble["gate"],
        "ambiguous": ensemble["ambiguous"],
        "calibrations": [{"ledger_id": c["ledger_id"], "run_id": str(run_id),
                          "period": c["period"], "gear": c["gear"]}
                         for c in replayed["calibrations"]],
        "summary": gears.summary(replayed),
        "rejections": replayed["rejections"],
        "records": replayed["records"],
    }


def view(run_id):
    with pool.connection() as conn:
        ensemble = _ensemble(_load(conn, run_id))
        return _view(conn, run_id, ensemble)


def record_calibration(run_id, actor_id, period, gear):
    with pool.connection() as conn:
        ledger_entries.lock_run(conn, run_id)
        ensemble = _ensemble(_load(conn, run_id))
        if not any(unit["period"] == period for unit in ensemble["units"]):
            raise Problem(422, "unknown_period", "That period is not part of this run.")
        # A receipt resolves a lost gear; re-asserting a period that already had a
        # known gear would silently rewrite history, so that is refused.
        unit = next(unit for unit in ensemble["units"] if unit["period"] == period)
        if unit["gear"] is not None and unit["gear"] != gear:
            raise Problem(409, "gear_already_known",
                          "That period's gear is already known; the receipt disagrees.")
        row = ledger_entries.post_calibration(conn, run_id, actor_id, period, gear)
        audit.record(conn, actor_id, "calibration.recorded", run_id,
                     {"period": period, "gear": gear})
    return {"ledger_id": row["id"], "run_id": str(run_id), "period": row["period"],
            "gear": row["gear"]}


def _claim_payload(observation_id, decision, ledger_id):
    accepted = decision["status"] == "claimed"
    return {"observation_id": observation_id,
            "status": "claimed" if accepted else "held",
            "accepted": accepted, "reason": decision["reason"],
            "reserve_bay": decision["reserve_bay"],
            "replacement_window_km": decision["replacement_window_km"],
            "basis_models": decision["basis_models"], "ledger_id": ledger_id}


def claim(run_id, actor_id, observation_id):
    with pool.connection() as conn:
        # Serialise poster order before reading the ledger.
        ledger_entries.lock_run(conn, run_id)
        ensemble = _ensemble(_load(conn, run_id))
        try:
            index = gears.candidate_index(ensemble, observation_id)
        except KeyError:
            raise Problem(422, "unknown_candidate", "That car is not awaiting a decision.") from None
        replayed = gears.replay(ensemble, _events(ledger_entries.entries(conn, run_id)))
        existing = next((record for record in replayed["records"]
                         if record["id"] == observation_id and record["status"] == "claimed"), None)
        if existing is not None:
            # Read an accepted claim back on the basis it was posted with.
            return _claim_payload(observation_id, {
                "status": "claimed", "reason": "already_claimed",
                "reserve_bay": existing["reserve_bay"],
                "replacement_window_km": existing["replacement_window_km"],
                "basis_models": existing["basis_models"]}, existing["ledger_id"])

        decision = gears.judge(ensemble, index, replayed["calibrations"])
        row = ledger_entries.post_claim(conn, run_id, actor_id, observation_id, decision)
        if row is None:
            # Lost the unique-claim race for this car: read the winner back.
            stored = ledger_entries.claim_for(conn, run_id, observation_id)
            return _claim_payload(observation_id, {
                "status": "claimed", "reason": "already_claimed",
                "reserve_bay": stored["reserve_bay"],
                "replacement_window_km": float(stored["replacement_window_km"]),
                "basis_models": stored["basis_models"]}, stored["id"])
        audit.record(conn, actor_id, "claim." + ("accepted" if row["accepted"] else "rejected"),
                     run_id, {"observation_id": observation_id, "reason": row["reason"]})
        stored = {"status": "claimed" if row["accepted"] else "held", "reason": row["reason"],
                  "reserve_bay": row["reserve_bay"], "basis_models": row["basis_models"],
                  "replacement_window_km": (float(row["replacement_window_km"])
                                            if row["replacement_window_km"] is not None else None)}
        return _claim_payload(observation_id, stored, row["id"])
