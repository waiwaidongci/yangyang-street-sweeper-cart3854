"""Pure decision rules: gear restoration, consensus claims, and the ledger."""
import pytest

from src.domain import gears
from src.domain.algorithm import analyze, ensemble, evaluate
from src.domain.contract import Parameters
from src.domain.fixture import gear_rows, sample_rows


def model(identifier, assignment, eligible=True, reserve=None, windows=None):
    return {"id": identifier, "assignment": assignment, "eligible": eligible,
            "reserve": reserve, "windows": windows, "metrics": {"weighted_holdout_mae": 10}}


def environment(models, candidates=("a",), units=None):
    units = units or [{"label": "P1", "period": "P1", "gear": None},
                      {"label": "P2", "period": "P2", "gear": None}]
    return {"candidates": list(candidates), "units": units, "ambiguous": [u["label"] for u in units
            if u["gear"] is None], "models": models}


# --------------------------------------------------------------------------- #
# Sand-ratio restoration
# --------------------------------------------------------------------------- #

def test_restore_complements_on_second_gear():
    assert gears.restore(30.0, 0) == 30.0
    assert gears.restore(30.0, 1) == 70.0
    assert gears.restore(gears.restore(12.5, 1), 1) == 12.5


def test_restore_rejects_unknown_gear():
    with pytest.raises(ValueError):
        gears.restore(30.0, 2)


def test_unit_meta_rejects_mixed_gear_period():
    rows = [{"id": "1", "period": "P1", "gear": 0},
            {"id": "2", "period": "P1", "gear": None}]
    with pytest.raises(ValueError):
        gears.unit_meta(rows)


def test_unit_meta_lists_periods_in_first_seen_order():
    rows = [{"id": "1", "period": "P2", "gear": 0},
            {"id": "2", "period": "P1", "gear": None},
            {"id": "3", "period": "P2", "gear": 0}]
    meta = gears.unit_meta(rows)
    assert [u["label"] for u in meta] == ["P2", "P1"]
    assert gears.ambiguous_units(meta) == ["P1"]


def test_hypotheses_enumerate_all_combinations():
    combinations = gears.hypotheses(["P1", "P2"])
    assert len(combinations) == 4
    assert {tuple(sorted(c.items())) for c in combinations} == {
        (("P1", 0), ("P2", 0)), (("P1", 0), ("P2", 1)),
        (("P1", 1), ("P2", 0)), (("P1", 1), ("P2", 1)),
    }


def test_hypotheses_refuses_oversized_enumeration():
    with pytest.raises(ValueError):
        gears.hypotheses([f"P{i}" for i in range(gears.MAX_AMBIGUOUS + 1)])


# --------------------------------------------------------------------------- #
# Consensus
# --------------------------------------------------------------------------- #

def test_claimable_window_is_shortest_and_requires_reserve_agreement():
    env = environment([
        model("P1=0;P2=0", {"P1": 0, "P2": 0}, reserve=[True, False], windows=[300.0, 500.0]),
        model("P1=1;P2=0", {"P1": 1, "P2": 0}, reserve=[True, False], windows=[280.0, 520.0]),
    ])
    decision = gears.judge(env, 0, [])
    assert decision["status"] == "claimable"
    assert decision["reserve_bay"] is True
    assert decision["replacement_window_km"] == 280.0
    assert decision["basis_models"] == ["P1=0;P2=0", "P1=1;P2=0"]


def test_reserve_disagreement_holds_even_when_all_pass_gate():
    env = environment([
        model("P1=0", {"P1": 0}, reserve=[True], windows=[300.0]),
        model("P1=1", {"P1": 1}, reserve=[False], windows=[500.0]),
    ])
    decision = gears.judge(env, 0, [])
    assert decision["status"] == "held"
    assert decision["reason"] == "reserve_disagreement"


def test_any_failing_model_holds_the_ticket():
    env = environment([
        model("P1=0", {"P1": 0}, eligible=True, reserve=[True], windows=[300.0]),
        model("P1=1", {"P1": 1}, eligible=False, reserve=[True], windows=[310.0]),
    ])
    decision = gears.judge(env, 0, [])
    assert decision["status"] == "held"
    assert decision["reason"] == "gate_failed"
    assert decision["failing_models"] == ["P1=1"]


def test_no_possible_model_after_calibration_holds_everything():
    env = environment([model("P1=0", {"P1": 0}, reserve=[True], windows=[300.0])])
    decision = gears.judge(env, 0, [{"period": "P1", "gear": 1}])
    assert decision["status"] == "held"
    assert decision["reason"] == "no_possible_model"


def test_calibration_excludes_only_its_own_period():
    env = environment([
        model("P1=0;P2=0", {"P1": 0, "P2": 0}, reserve=[True], windows=[100.0]),
        model("P1=1;P2=0", {"P1": 1, "P2": 0}, reserve=[True], windows=[200.0]),
        model("P1=0;P2=1", {"P1": 0, "P2": 1}, reserve=[True], windows=[300.0]),
        model("P1=1;P2=1", {"P1": 1, "P2": 1}, reserve=[True], windows=[400.0]),
    ])
    survivors = gears.possible_models(env, [{"period": "P1", "gear": 1}])
    assert [m["id"] for m in survivors] == ["P1=1;P2=0", "P1=1;P2=1"]


# --------------------------------------------------------------------------- #
# Ledger
# --------------------------------------------------------------------------- #

def test_late_calibration_excludes_wrong_gear_and_rejudges_unclaimed():
    env = environment([
        model("P1=0;P2=0", {"P1": 0, "P2": 0}, reserve=[True, False], windows=[300.0, 500.0]),
        model("P1=1;P2=0", {"P1": 1, "P2": 0}, reserve=[True, False], windows=[280.0, 520.0]),
        model("P1=0;P2=1", {"P1": 0, "P2": 1}, reserve=[False, True], windows=[600.0, 100.0]),
        model("P1=1;P2=1", {"P1": 1, "P2": 1}, reserve=[False, True], windows=[620.0, 120.0]),
    ], candidates=("a", "b"))
    events = [{"type": "calibration", "period": "P2", "gear": 0, "ledger_id": 1}]
    view = gears.replay(env, events)
    assert {r["id"]: r["status"] for r in view["records"]} == {"a": "claimable", "b": "claimable"}
    assert all(r["basis_models"] == ["P1=0;P2=0", "P1=1;P2=0"] for r in view["records"])


def test_claim_frozen_on_original_basis_ignores_later_calibration():
    env = environment([model("P1=0", {"P1": 0}, reserve=[True], windows=[300.0])])
    events = [
        {"type": "claim", "observation_id": "a", "ledger_id": 1},
        {"type": "calibration", "period": "P1", "gear": 1, "ledger_id": 2},
    ]
    record = {r["id"]: r for r in gears.replay(env, events)["records"]}["a"]
    assert record["status"] == "claimed"
    assert record["frozen"] is True
    assert record["basis_models"] == ["P1=0"]
    assert record["replacement_window_km"] == 300.0


def test_stored_decision_is_read_back_verbatim():
    env = environment([model("P1=0", {"P1": 0}, reserve=[True], windows=[300.0])])
    stored = {"status": "claimable", "reason": "consensus", "reserve_bay": True,
              "replacement_window_km": 287.5, "basis_models": ["P1=0"], "eligible": True}
    events = [{"type": "claim", "observation_id": "a", "ledger_id": 5, "decision": stored}]
    record = {r["id"]: r for r in gears.replay(env, events)["records"]}["a"]
    assert record["replacement_window_km"] == 287.5
    assert record["ledger_id"] == 5


def test_claim_after_calibration_uses_calibrated_models():
    env = environment([
        model("P1=0", {"P1": 0}, reserve=[True], windows=[300.0]),
        model("P1=1", {"P1": 1}, reserve=[True], windows=[200.0]),
    ])
    events = [
        {"type": "calibration", "period": "P1", "gear": 1, "ledger_id": 1},
        {"type": "claim", "observation_id": "a", "ledger_id": 2},
    ]
    record = {r["id"]: r for r in gears.replay(env, events)["records"]}["a"]
    assert record["basis_models"] == ["P1=1"]
    assert record["replacement_window_km"] == 200.0


def test_race_resolved_by_ledger_id_not_event_order():
    env = environment([
        model("P1=0", {"P1": 0}, reserve=[True], windows=[300.0]),
        model("P1=1", {"P1": 1}, reserve=[True], windows=[200.0]),
    ])
    # Claim is listed first but posts second; the calibration (id 1) wins.
    events = [
        {"type": "claim", "observation_id": "a", "ledger_id": 2},
        {"type": "calibration", "period": "P1", "gear": 1, "ledger_id": 1},
    ]
    record = {r["id"]: r for r in gears.replay(env, events)["records"]}["a"]
    assert record["basis_models"] == ["P1=1"]
    assert record["replacement_window_km"] == 200.0


def test_second_claim_rejected_as_already_claimed():
    env = environment([model("P1=0", {"P1": 0}, reserve=[True], windows=[300.0])])
    events = [
        {"type": "claim", "observation_id": "a", "ledger_id": 1},
        {"type": "claim", "observation_id": "a", "ledger_id": 2},
    ]
    view = gears.replay(env, events)
    assert view["rejections"] == [{"id": "a", "status": "rejected",
                                   "reason": "already_claimed", "ledger_id": 2}]


def test_summary_counts_states():
    env = environment([
        model("P1=0", {"P1": 0}, reserve=[True, False], windows=[300.0, 500.0]),
        model("P1=1", {"P1": 1}, reserve=[True, True], windows=[200.0, 400.0]),
    ], candidates=("a", "b"))
    view = gears.replay(env, [{"type": "claim", "observation_id": "a", "ledger_id": 1}])
    assert gears.summary(view) == {"total": 2, "claimed": 1, "claimable": 0,
                                   "held": 1, "rejected_attempts": 0}


# --------------------------------------------------------------------------- #
# Algorithm integration
# --------------------------------------------------------------------------- #

def test_single_mode_preserves_historical_metrics():
    rows = sample_rows()
    reference = evaluate(rows, Parameters(tree_depth=5))
    a = analyze(rows, Parameters(tree_depth=5))
    assert a["mode"] == "single"
    assert a["ensemble"] is None
    assert a["result"]["metrics"] == reference["metrics"]


def test_ensemble_enumerates_every_ambiguous_combination():
    rows = gear_rows(ambiguous=("P2", "P4"))
    a = analyze(rows, Parameters(tree_depth=5))
    assert a["mode"] == "ensemble"
    assert len(a["ensemble"]["models"]) == 4
    assert a["ensemble"]["ambiguous"] == ["P2", "P4"]
    assert a["result"]["diagnostics"]["models"] == 4


def test_ensemble_reports_worst_case_gate_metric():
    rows = gear_rows(ambiguous=("P2", "P4"))
    a = analyze(rows, Parameters(tree_depth=5))
    models = a["ensemble"]["models"]
    assert a["result"]["metrics"]["weighted_holdout_mae"] == max(
        m["metrics"]["weighted_holdout_mae"] for m in models)


def test_every_ambiguous_combination_trains_on_same_candidates():
    rows = gear_rows()
    env = ensemble(rows, Parameters(tree_depth=5))
    length = len(env["candidates"])
    assert all(len(m["windows"]) == length and len(m["reserve"]) == length
               for m in env["models"])
