"""Gear ambiguity, consensus claims, and the calibration/claim ledger.

The sand-ratio table is one station instrument, read in one of two gears. A raw
``grit_pct`` reading only becomes a true sand ratio once its gear is known: the
same physical ratio reads ``r`` under gear 0 and ``100 - r`` under gear 1. When
the table was switched, several recording periods (时段) lost track of which
gear they used. Because the table is shared, every record in one period was read
under that period's single gear.

Each period is restored under a single gear, so the period is the unit of
ambiguity. Every combination of gears across the ambiguous periods is trained and
validated against the *same* retained holdout batch. A car's brush-change ticket
may be taken by the garage only when all still-possible models clear the original
gate *and* agree on whether that car needs a bay reserved; the handed window is
the shortest of those models. Other tickets are held.

A late calibration record (校表记录), scoped to the period it covers, excludes the
combinations that put the wrong gear on that period; still-unclaimed tickets are
re-judged on the remaining models. When a calibration receipt and a claim race,
the ledger posting order decides; a claim that was already posted is read back on
the basis it was posted with.

This module is pure: it maps plain dictionaries to plain dictionaries so the
decision rules can be checked without a database.
"""

import itertools

GEARS = (0, 1)
RESERVE_BAY_KM = 420.0
# 2**7 = 128 hypotheses keeps every candidate's window list bounded.
MAX_AMBIGUOUS = 7


# --------------------------------------------------------------------------- #
# Sand-ratio restoration
# --------------------------------------------------------------------------- #

def restore(reading, gear):
    """Restore a raw table reading to the true sand ratio under ``gear``."""
    if gear == 0:
        return reading
    if gear == 1:
        return 100.0 - reading
    raise ValueError("Gear must be 0 or 1.")


def period_of(row):
    """The recording period a row belongs to, or ``None`` for an unsegmented row."""
    return row.get("period")


def gear_of(row):
    """The gear recorded for a row, or ``None`` when its period lost it."""
    gear = row.get("gear")
    return int(gear) if gear is not None else None


def unit_meta(rows):
    """Describe each recording period in first-seen order.

    A period is one source of sand readings, so it must carry a single gear
    throughout: rows that recorded a gear and rows that lost it cannot share a
    period. Rows with no period are plain and carry no gear.
    """
    ordered = []
    index = {}
    for row in rows:
        period = period_of(row)
        if period is None:
            continue
        gear = gear_of(row)
        if period in index:
            if index[period]["gear"] != gear:
                raise ValueError(f"Period {period!r} mixes ambiguous and known gears.")
        else:
            unit = {"label": period, "period": period, "gear": gear}
            index[period] = unit
            ordered.append(unit)
    return ordered


def ambiguous_units(meta):
    """Periods whose gear was lost and must therefore be enumerated."""
    return [unit["label"] for unit in meta if unit["gear"] is None]


def gear_for(row, assignment):
    """The gear a row is restored under for one hypothesis, or ``None`` if plain."""
    gear = gear_of(row)
    if gear is not None:
        return gear
    period = period_of(row)
    if period is None:
        return None
    return assignment.get(period, 0)


# --------------------------------------------------------------------------- #
# Hypotheses
# --------------------------------------------------------------------------- #

def hypothesis_key(assignment):
    """Stable identifier for a gear assignment, e.g. ``P1=0;P3=1``."""
    if not assignment:
        return "base"
    return ";".join(f"{period}={assignment[period]}" for period in sorted(assignment))


def hypotheses(ambiguous):
    """Every assignment of a gear to each ambiguous period label."""
    if len(ambiguous) > MAX_AMBIGUOUS:
        raise ValueError(
            f"At most {MAX_AMBIGUOUS} ambiguous segments can be enumerated "
            f"(found {len(ambiguous)})."
        )
    return [dict(zip(ambiguous, combo))
            for combo in itertools.product(GEARS, repeat=len(ambiguous))]


# --------------------------------------------------------------------------- #
# Model possibility and consensus
# --------------------------------------------------------------------------- #

def calibration_covers(calibration, unit):
    """A calibration covers the period it names."""
    return calibration["period"] == unit["period"]


def consistent(assignment, units, calibrations):
    """True when a hypothesis does not contradict any posted calibration."""
    for calibration in calibrations:
        for unit in units:
            if unit["label"] not in assignment:
                continue
            if (calibration_covers(calibration, unit)
                    and assignment[unit["label"]] != calibration["gear"]):
                return False
    return True


def possible_models(ensemble, calibrations):
    """Models still consistent with the calibrations posted so far."""
    units = ensemble["units"]
    return [model for model in ensemble["models"]
            if consistent(model["assignment"], units, calibrations)]


def candidate_index(ensemble, observation_id):
    try:
        return ensemble["candidates"].index(observation_id)
    except ValueError:
        raise KeyError(observation_id) from None


def judge(ensemble, index, calibrations):
    """Decide one candidate under the models still possible after calibration."""
    survivors = possible_models(ensemble, calibrations)
    basis = [model["id"] for model in survivors]
    if not survivors:
        return {"status": "held", "reason": "no_possible_model", "reserve_bay": None,
                "replacement_window_km": None, "basis_models": basis, "eligible": False}

    failing = [model["id"] for model in survivors if not model["eligible"]]
    if failing:
        return {"status": "held", "reason": "gate_failed", "reserve_bay": None,
                "replacement_window_km": None, "basis_models": basis,
                "failing_models": failing, "eligible": False}

    reserves = {bool(model["reserve"][index]) for model in survivors}
    if len(reserves) != 1:
        return {"status": "held", "reason": "reserve_disagreement", "reserve_bay": None,
                "replacement_window_km": None, "basis_models": basis, "eligible": True}

    window = min(model["windows"][index] for model in survivors)
    return {"status": "claimable", "reason": "consensus", "reserve_bay": reserves.pop(),
            "replacement_window_km": window, "basis_models": basis, "eligible": True}


# --------------------------------------------------------------------------- #
# Ledger
# --------------------------------------------------------------------------- #

def _calibration(event):
    return {"period": event["period"], "gear": int(event["gear"]),
            "ledger_id": event["ledger_id"]}


def replay(ensemble, events):
    """Apply ledger events in posting order and return the per-candidate view.

    ``events`` are calibrations and claims, each carrying a ``ledger_id``. A
    calibration only affects claims posted *after* it. A claim carries the
    decision frozen when it was posted; when that decision is supplied it is read
    back verbatim, so a later calibration cannot change an accepted claim even
    if it would have excluded that claim's basis.
    """
    ordered = sorted(events, key=lambda event: event["ledger_id"])
    calibrations = []
    claimed = {}
    rejections = []
    for event in ordered:
        kind = event["type"]
        if kind == "calibration":
            calibrations.append(_calibration(event))
            continue
        if kind != "claim":
            raise ValueError(f"Unknown ledger event {kind!r}.")
        observation_id = event["observation_id"]
        if observation_id in claimed:
            rejections.append({"id": observation_id, "status": "rejected",
                               "reason": "already_claimed", "ledger_id": event["ledger_id"]})
            continue
        decision = event.get("decision")
        if decision is None:
            index = candidate_index(ensemble, observation_id)
            decision = judge(ensemble, index, calibrations)
        if decision["status"] == "claimable":
            claimed[observation_id] = {
                "ledger_id": event["ledger_id"], "reserve_bay": decision["reserve_bay"],
                "replacement_window_km": decision["replacement_window_km"],
                "basis_models": decision["basis_models"],
            }
        else:
            rejections.append({"id": observation_id, "status": "rejected",
                               "reason": decision["reason"], "ledger_id": event["ledger_id"]})

    records = []
    for index, observation_id in enumerate(ensemble["candidates"]):
        if observation_id in claimed:
            claim = claimed[observation_id]
            records.append({
                "id": observation_id, "status": "claimed", "reason": "claimed",
                "reserve_bay": claim["reserve_bay"],
                "replacement_window_km": claim["replacement_window_km"],
                "basis_models": claim["basis_models"], "eligible": True,
                "frozen": True, "ledger_id": claim["ledger_id"],
            })
        else:
            records.append({"id": observation_id, **judge(ensemble, index, calibrations),
                            "frozen": False, "ledger_id": None})
    return {"calibrations": calibrations, "records": records, "rejections": rejections}


def summary(view):
    records = view["records"]
    claimed = sum(record["status"] == "claimed" for record in records)
    claimable = sum(record["status"] == "claimable" for record in records)
    held = sum(record["status"] == "held" for record in records)
    return {"total": len(records), "claimed": claimed, "claimable": claimable,
            "held": held, "rejected_attempts": len(view["rejections"])}
