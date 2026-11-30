"""Integration tests against a real Postgres and Redis.

These exercise the gear-ambiguity workflow end to end: import a batch with lost
sand-ratio gears, run every hypothesis, approve against the worst case, then post
calibrations and claims through the HTTP ledger. They are skipped unless
WORKFLOW_TEST_DATABASE and WORKFLOW_TEST_REDIS point at live services, so the
default ``pytest`` run stays hermetic.
"""
import os
import threading

import pytest

from src.domain.fixture import gear_rows, sample_rows

DATABASE = os.environ.get("WORKFLOW_TEST_DATABASE")
REDIS = os.environ.get("WORKFLOW_TEST_REDIS")

pytestmark = pytest.mark.skipif(
    not (DATABASE and REDIS),
    reason="set WORKFLOW_TEST_DATABASE and WORKFLOW_TEST_REDIS to run integration tests",
)


@pytest.fixture(scope="module")
def client():
    os.environ["DATABASE_URL"] = DATABASE
    os.environ["REDIS_URL"] = REDIS
    os.environ["JWT_SECRET"] = "x" * 48
    os.environ.setdefault("SEED_DEMO", "false")

    from fastapi.testclient import TestClient
    from src.app import app
    from src.database import migrate, pool
    from src.models import users
    from src.security import password_digest

    pool.open(wait=True)
    migrate()
    with pool.connection() as conn:
        for role in ("analyst", "reviewer", "reader"):
            if users.by_username(conn, role) is None:
                users.insert(conn, role, role, password_digest("Local-street-2026!"))
    with TestClient(app) as test:
        yield test
    pool.close()


def login(client, name):
    r = client.post("/api/auth/login", json={"username": name, "password": "Local-street-2026!"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def run_ensemble(client, name, rows):
    from src.services.compute import process_one

    analyst = login(client, "analyst")
    reviewer = login(client, "reviewer")
    r = client.post("/api/brush-wear-shifts", headers=analyst, json={"name": name, "rows": rows})
    assert r.status_code == 201, r.text
    dataset_id = r.json()["id"]
    r = client.post("/api/runs", headers=analyst,
                    json={"dataset_id": dataset_id, "parameters": {"tree_depth": 5}})
    assert r.status_code == 202, r.text
    run_id = r.json()["id"]
    while process_one():
        pass
    return analyst, reviewer, run_id


def test_ensemble_run_approves_and_claims(client):
    analyst, reviewer, run_id = run_ensemble(client, "it-ensemble.csv", gear_rows())
    detail = client.get(f"/api/runs/{run_id}", headers=analyst).json()
    assert detail["state"] == "succeeded"
    assert detail["report"]["mode"] == "ensemble"
    assert len(detail["report"]["ensemble"]["models"]) == 4

    r = client.put(f"/api/runs/{run_id}/review", headers=reviewer,
                   json={"verdict": "approve", "note": "worst-case gate met across hypotheses"})
    assert r.status_code == 200, r.text

    view = client.get(f"/api/runs/{run_id}/ledger", headers=analyst).json()
    target = next(rec["id"] for rec in view["records"] if rec["status"] == "claimable")
    r = client.post(f"/api/runs/{run_id}/claims", headers=analyst, json={"observation_id": target})
    assert r.status_code == 201, r.text
    claim = r.json()
    assert claim["status"] == "claimed" and claim["accepted"] is True

    # A repeat claim is read back on the basis it was posted with.
    again = client.post(f"/api/runs/{run_id}/claims", headers=analyst,
                        json={"observation_id": target}).json()
    assert again["reason"] == "already_claimed" and again["ledger_id"] == claim["ledger_id"]
    assert again["replacement_window_km"] == claim["replacement_window_km"]


def test_late_calibration_excludes_models_but_not_frozen_claim(client):
    analyst, reviewer, run_id = run_ensemble(client, "it-calibration.csv", gear_rows())
    client.put(f"/api/runs/{run_id}/review", headers=reviewer,
               json={"verdict": "approve", "note": "approval before late calibration"})
    view = client.get(f"/api/runs/{run_id}/ledger", headers=analyst).json()
    target = next(rec["id"] for rec in view["records"] if rec["status"] == "claimable")
    claim = client.post(f"/api/runs/{run_id}/claims", headers=analyst,
                        json={"observation_id": target}).json()

    r = client.post(f"/api/runs/{run_id}/calibrations", headers=reviewer,
                    json={"period": "P2", "gear": 1})
    assert r.status_code == 201, r.text

    after = client.get(f"/api/runs/{run_id}/ledger", headers=analyst).json()
    assert len(after["calibrations"]) == 1
    frozen = next(rec for rec in after["records"] if rec["id"] == target)
    assert frozen["frozen"] and frozen["status"] == "claimed"
    assert frozen["basis_models"] == claim["basis_models"]
    for rec in after["records"]:
        if rec["status"] != "claimed" and rec["basis_models"]:
            assert all("P2=1" in basis for basis in rec["basis_models"])


def test_calibration_and_claim_race_follows_posting_order(client):
    analyst, reviewer, run_id = run_ensemble(client, "it-race.csv", gear_rows())
    client.put(f"/api/runs/{run_id}/review", headers=reviewer,
               json={"verdict": "approve", "note": "race harness approval across hypotheses"})
    view = client.get(f"/api/runs/{run_id}/ledger", headers=analyst).json()
    target = next(rec["id"] for rec in view["records"] if rec["status"] == "claimable")

    results = {}
    barrier = threading.Barrier(2)

    def calibration():
        barrier.wait()
        r = client.post(f"/api/runs/{run_id}/calibrations", headers=reviewer,
                        json={"period": "P2", "gear": 1})
        results["calibration"] = r.json()

    def claim():
        barrier.wait()
        r = client.post(f"/api/runs/{run_id}/claims", headers=analyst,
                        json={"observation_id": target})
        results["claim"] = r.json()

    threads = [threading.Thread(target=calibration), threading.Thread(target=claim)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    calibration_id = results["calibration"]["ledger_id"]
    claim = results["claim"]
    if calibration_id < claim["ledger_id"]:
        assert all("P2=1" in basis for basis in claim["basis_models"])
    else:
        assert claim["accepted"] is True
    replayed = client.get(f"/api/runs/{run_id}/ledger", headers=analyst).json()
    assert replayed["calibrations"][0]["ledger_id"] == calibration_id
    frozen = next(rec for rec in replayed["records"] if rec["id"] == target
                  and rec["status"] == "claimed")
    assert frozen["ledger_id"] == claim["ledger_id"]


def test_single_mode_run_refuses_ledger(client):
    from src.services.compute import process_one

    analyst = login(client, "analyst")
    reviewer = login(client, "reviewer")
    r = client.post("/api/brush-wear-shifts", headers=analyst,
                    json={"name": "it-plain.csv", "rows": sample_rows()})
    dataset_id = r.json()["id"]
    r = client.post("/api/runs", headers=analyst,
                    json={"dataset_id": dataset_id, "parameters": {"tree_depth": 5}})
    run_id = r.json()["id"]
    while process_one():
        pass
    detail = client.get(f"/api/runs/{run_id}", headers=analyst).json()
    assert detail["report"]["mode"] == "single" and "ensemble" not in detail["report"]
    client.put(f"/api/runs/{run_id}/review", headers=reviewer,
               json={"verdict": "approve", "note": "historic single-model gate met"})
    r = client.get(f"/api/runs/{run_id}/ledger", headers=analyst)
    assert r.status_code == 409 and r.json()["code"] == "no_gear_ambiguity"
