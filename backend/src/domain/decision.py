"""Handoff criterion for 街扫刷盘更换窗口."""


RULE = {"metric": 'weighted_holdout_mae', "operator": '<=', "threshold": 65,
        "success_action": 'book_brush_replacement_bay', "fallback_action": 'request_brush_wear_measurement'}


def handoff(result):
    value = result["metrics"][RULE["metric"]]
    eligible = value <= RULE["threshold"]
    return {
        **RULE, "observed": value, "eligible": eligible,
        "action": RULE["success_action"] if eligible else RULE["fallback_action"],
        "review_ids": [row["id"] for row in result["records"] if row["review"]],
    }
