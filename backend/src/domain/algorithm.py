"""Estimate a conservative workshop window for brush-disc maintenance.

The sand-ratio channel is restored per recording unit under a gear before it is
used as a feature. When some units lost their gear, ``analyze`` enumerates every
gear hypothesis and fits one cost-sensitive tree per hypothesis on the same
shared split, so the models are directly comparable on a common holdout. The
consensus rules that consume the per-hypothesis models live in
``src/domain/gears.py``.
"""

import numpy as np
from sklearn.model_selection import train_test_split
from sklearn.tree import DecisionTreeRegressor

from src.domain import gears
from src.domain.decision import RULE
from src.domain.numeric import matrix, number

CHANNELS = ("grit_pct", "contact_kpa", "cobbled_pct")
GRIT = "grit_pct"
RESERVED_KM = 420.0
HOLDOUT_MIN = 28


def weighted_shortfall(actual, forecast, cost):
    return float(np.average(np.maximum(forecast - actual, 0), weights=cost))


def _restore_features(rows, assignment):
    """Restore the sand-ratio channel for every row under ``assignment``."""
    plain = all(row.get("gear") is None and row.get("period") is None for row in rows)
    if not assignment and plain:
        return matrix(rows, CHANNELS)
    restored = []
    for row in rows:
        gear = gears.gear_for(row, assignment)
        restored.append({
            **row,
            GRIT: gears.restore(row[GRIT], gear) if gear is not None else row[GRIT],
        })
    return matrix(restored, CHANNELS)


def _split(rows):
    history = np.array([index for index, row in enumerate(rows) if row["observed"]], dtype=int)
    candidates = [index for index, row in enumerate(rows) if not row["observed"]]
    if len(history) < HOLDOUT_MIN:
        raise ValueError("At least 28 completed brush-life tickets are required.")
    training, validation = train_test_split(history, test_size=0.25, random_state=61)
    fit, calibration = train_test_split(training, test_size=0.23, random_state=26)
    return candidates, fit, calibration, validation


def _fit(rows, feature, candidates, fit, calibration, validation, depth):
    """Fit one cost-sensitive tree and score it on the shared holdout."""
    remaining = matrix(rows, ["remaining_km"]).ravel()
    cost = matrix(rows, ["service_cost"]).ravel()
    tree = DecisionTreeRegressor(max_depth=depth, min_samples_leaf=5, random_state=61)
    tree.fit(feature[fit], remaining[fit], sample_weight=cost[fit])
    holdout = tree.predict(feature[validation])
    # Use a one-sided calibration buffer estimated from the actual overrun tail.
    buffer_km = max(float(np.quantile(tree.predict(feature[calibration]) - remaining[calibration], 0.8)), 0.0)
    booked = np.maximum(holdout - buffer_km, 0)
    output_indices = np.asarray(candidates, dtype=int) if candidates else validation

    estimates = tree.predict(feature[output_indices])
    nodes = tree.apply(feature[output_indices])
    leaf_support = {int(node): int(count) for node, count in
                    zip(*np.unique(tree.apply(feature[fit]), return_counts=True))}
    records = []
    for index, estimate, node in zip(output_indices, estimates, nodes):
        conservative = max(0.0, estimate - buffer_km)
        records.append({
            "id": rows[index]["id"], "replacement_window_km": number(conservative),
            "estimated_remaining_km": number(estimate), "matching_history_count": leaf_support[node],
            "service_cost": number(cost[index]), "reserve_bay": bool(conservative <= RESERVED_KM),
            "review": bool((conservative <= RESERVED_KM and cost[index] >= 4) or leaf_support[node] <= 7),
        })

    metrics = {
        "weighted_holdout_mae": number(np.average(np.abs(holdout - remaining[validation]), weights=cost[validation])),
        "weighted_overshoot_before_buffer": number(weighted_shortfall(remaining[validation], holdout, cost[validation])),
        "weighted_overshoot_after_buffer": number(weighted_shortfall(remaining[validation], booked, cost[validation])),
    }
    diagnostics = {
        "holdout_count": len(validation), "calibration_count": len(calibration),
        "release_source": "pending" if candidates else "holdout",
        "buffer_km": number(buffer_km), "tree_leaves": int(tree.get_n_leaves()),
        "split_importance": dict(zip(CHANNELS, map(number, tree.feature_importances_))),
    }
    return metrics, diagnostics, records


def _models(rows, params):
    """Fit one model per gear hypothesis over the shared split."""
    rows = sorted(rows, key=lambda row: row["id"])
    units = gears.unit_meta(rows)
    ambiguous = gears.ambiguous_units(units)
    assignments = gears.hypotheses(ambiguous)
    candidates, fit, calibration, validation = _split(rows)
    ordered_ids = [rows[index]["id"] for index in candidates]
    fitted = []
    for assignment in assignments:
        feature = _restore_features(rows, assignment)
        metrics, diagnostics, records = _fit(
            rows, feature, candidates, fit, calibration, validation, params.tree_depth)
        fitted.append({
            "id": gears.hypothesis_key(assignment), "assignment": assignment,
            "metrics": metrics, "diagnostics": diagnostics, "records": records,
        })
    return rows, units, ambiguous, ordered_ids, fitted


def _environment(rows, units, ambiguous, ordered_ids, fitted):
    """Assemble the comparable-model view shared by ``ensemble`` and ``analyze``."""
    models = []
    for model in fitted:
        by_id = {record["id"]: record for record in model["records"]}
        models.append({
            "id": model["id"], "assignment": model["assignment"], "metrics": model["metrics"],
            "eligible": model["metrics"]["weighted_holdout_mae"] <= RULE["threshold"],
            "reserve": [bool(by_id[oid]["reserve_bay"]) for oid in ordered_ids],
            "windows": [by_id[oid]["replacement_window_km"] for oid in ordered_ids],
        })
    return {
        "gears": list(gears.GEARS), "units": units, "ambiguous": ambiguous,
        "candidates": ordered_ids,
        "gate": {"metric": RULE["metric"], "operator": RULE["operator"], "threshold": RULE["threshold"]},
        "reserve_bay_km": RESERVED_KM, "models": models,
    }


def evaluate(rows, params):
    """Single reference model. Recorded gears are honoured; lost gears read gear 0."""
    _, _, _, _, fitted = _models(rows, params)
    model = fitted[0]
    return {"metrics": model["metrics"], "diagnostics": model["diagnostics"], "records": model["records"]}


def ensemble(rows, params):
    """Fit every gear hypothesis and expose models aligned to one candidate order."""
    _, units, ambiguous, ordered_ids, fitted = _models(rows, params)
    return _environment(rows, units, ambiguous, ordered_ids, fitted)


def _aggregate(fitted):
    """Worst case across hypotheses: the binding figure for the shared gate."""
    keys = fitted[0]["metrics"].keys()
    return {key: max(model["metrics"][key] for model in fitted) for key in keys}


def analyze(rows, params):
    """Produce one run's report payload, activating consensus only when gears are lost.

    Without ambiguous periods this is exactly the historical single-model
    result. With ambiguity it returns every hypothesis, the worst-case metrics
    that drive the gate review, and one consensus record per candidate.
    """
    rows, units, ambiguous, ordered_ids, fitted = _models(rows, params)
    if not ambiguous:
        model = fitted[0]
        result = {"metrics": model["metrics"], "diagnostics": model["diagnostics"],
                  "records": model["records"]}
        return {"mode": "single", "result": result, "ensemble": None}

    environment = _environment(rows, units, ambiguous, ordered_ids, fitted)
    base = {record["id"]: record for record in fitted[0]["records"]}
    records = []
    for index, observation_id in enumerate(ordered_ids):
        decision = gears.judge(environment, index, [])
        reference = base[observation_id]
        claimable = decision["status"] == "claimable"
        records.append({
            "id": observation_id,
            "replacement_window_km": decision["replacement_window_km"] if claimable else reference["replacement_window_km"],
            "estimated_remaining_km": reference["estimated_remaining_km"],
            "matching_history_count": reference["matching_history_count"],
            "service_cost": reference["service_cost"],
            "reserve_bay": decision["reserve_bay"] if claimable else None,
            "review": decision["status"] == "held",
            "status": decision["status"], "reason": decision["reason"],
            "basis_models": decision["basis_models"],
        })

    diagnostics = {**fitted[0]["diagnostics"], "models": len(environment["models"]),
                   "ambiguous": ambiguous}
    result = {"metrics": _aggregate(fitted), "diagnostics": diagnostics, "records": records}
    return {"mode": "ensemble", "result": result, "ensemble": environment}
