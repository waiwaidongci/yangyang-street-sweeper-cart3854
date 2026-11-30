"""Sample observations for the documented workflow."""
import numpy as np


SEGMENTS = ("north", "south", "quay", "market", "depot", "hill", "yard")


def observation(i, rng):
    grit = rng.uniform(8, 92)
    pressure = rng.uniform(18, 56)
    cobbles = rng.uniform(0, 90)
    cost = rng.uniform(1, 7)
    distance = (650 - 120 * (grit > 50) - 115 * (pressure > 34)
                - 80 * (cobbles > 45) - 50 * (grit > 70 and pressure > 34))
    distance += rng.normal(0, 14)
    observed = int(i % 6 != 0)
    return {"grit_pct": grit, "contact_kpa": pressure, "cobbled_pct": cobbles,
            "service_cost": cost, "remaining_km": distance if observed else 0.0, "observed": observed}


def sample_rows():
    rng = np.random.default_rng(759)
    rows = []
    for i in range(180):
        fields = observation(i, rng)
        values = {key: value.item() if isinstance(value, np.generic) else value for key, value in fields.items()}
        rows.append({"id": f"street-swe-{i + 1:03d}", **values})
    return rows


def gear_rows(ambiguous=("P2", "P4")):
    """Rows whose sand ratio was read under a known table gear, except for two periods.

    The table is one station instrument, so each recording period is read under
    a single gear. The physical ratio is drawn first; the recorded ``grit_pct``
    is the reading under that period's gear, so a lost gear only changes how the
    reading is restored. The two ambiguous periods are mostly still-pending
    tickets, which is why they can be lost without invalidating the fitted
    history: every gear hypothesis still clears the gate, but the hypotheses
    disagree about individual cars.
    """
    rng = np.random.default_rng(759)
    periods = ["P1", "P2", "P3", "P4", "P5", "P6"]
    gear_by_period = {period: index % 2 for index, period in enumerate(periods)}
    rows = []
    for i in range(180):
        period = periods[i % len(periods)]
        gear = gear_by_period[period]
        row = observation(i, rng)
        true_ratio = row["grit_pct"]
        reading = true_ratio if gear == 0 else 100.0 - true_ratio
        values = {key: value.item() if isinstance(value, np.generic) else value for key, value in row.items()}
        values["grit_pct"] = reading
        if period in ambiguous:
            observed = int(rng.random() < 0.35)
            values["observed"] = observed
            if not observed:
                values["remaining_km"] = 0.0
        record = {"id": f"street-seg-{i + 1:03d}", **values,
                  "segment": f"line-{i % len(SEGMENTS)}", "period": period,
                  "gear": None if period in ambiguous else gear}
        rows.append(record)
    return rows
