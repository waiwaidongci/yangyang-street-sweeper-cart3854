"""Estimate a conservative workshop window for brush-disc maintenance."""

import numpy as np
from sklearn.model_selection import train_test_split
from sklearn.tree import DecisionTreeRegressor

from src.domain.numeric import matrix, number


CHANNELS = ("grit_pct", "contact_kpa", "cobbled_pct")


def weighted_shortfall(actual, forecast, cost):
    return float(np.average(np.maximum(forecast - actual, 0), weights=cost))


def evaluate(rows, params):
    rows = sorted(rows, key=lambda row: row["id"])
    feature = matrix(rows, CHANNELS)
    remaining = matrix(rows, ["remaining_km"]).ravel()
    cost = matrix(rows, ["service_cost"]).ravel()
    history = np.array([index for index, row in enumerate(rows) if row["observed"]], dtype=int)
    candidates = [index for index, row in enumerate(rows) if not row["observed"]]
    if len(history) < 28:
        raise ValueError("At least 28 completed brush-life tickets are required.")

    training, validation = train_test_split(history, test_size=0.25, random_state=61)
    fit, calibration = train_test_split(training, test_size=0.23, random_state=26)
    tree = DecisionTreeRegressor(max_depth=params.tree_depth, min_samples_leaf=5, random_state=61)
    tree.fit(feature[fit], remaining[fit], sample_weight=cost[fit])
    holdout = tree.predict(feature[validation])
    # Use a one-sided calibration buffer estimated from the actual overrun tail.
    buffer_km = max(float(np.quantile(tree.predict(feature[calibration]) - remaining[calibration], 0.8)), 0.0)
    booked = np.maximum(holdout - buffer_km, 0)
    output_indices = validation
    fitted_indices = fit
    if candidates:
        output_indices = np.asarray(candidates, dtype=int)

    estimates = tree.predict(feature[output_indices])
    nodes = tree.apply(feature[output_indices])
    leaf_support = {int(node): int(count) for node, count in
                    zip(*np.unique(tree.apply(feature[fitted_indices]), return_counts=True))}
    records = []
    for index, estimate, node in zip(output_indices, estimates, nodes):
        conservative = max(0.0, estimate - buffer_km)
        records.append({
            "id": rows[index]["id"], "replacement_window_km": number(conservative),
            "estimated_remaining_km": number(estimate), "matching_history_count": leaf_support[node],
            "service_cost": number(cost[index]), "reserve_bay": bool(conservative <= 420),
            "review": bool((conservative <= 420 and cost[index] >= 4) or leaf_support[node] <= 7),
        })

    return {
        "metrics": {
            "weighted_holdout_mae": number(np.average(np.abs(holdout - remaining[validation]), weights=cost[validation])),
            "weighted_overshoot_before_buffer": number(weighted_shortfall(remaining[validation], holdout, cost[validation])),
            "weighted_overshoot_after_buffer": number(weighted_shortfall(remaining[validation], booked, cost[validation])),
        },
        "diagnostics": {"holdout_count": len(validation), "calibration_count": len(calibration), "release_source": "pending" if candidates else "holdout",
                        "buffer_km": number(buffer_km), "tree_leaves": int(tree.get_n_leaves()),
                        "split_importance": dict(zip(CHANNELS, map(number, tree.feature_importances_)))},
        "records": records,
    }
