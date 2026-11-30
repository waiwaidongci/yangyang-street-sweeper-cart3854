"""Sample observations for the documented workflow."""
import numpy as np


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
