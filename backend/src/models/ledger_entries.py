"""The calibration/claim ledger. Both share one identity sequence.

Posting order across a calibration receipt and a claim is fixed by the ledger
sequence, so a race between them is resolved by whoever is admitted first. The
service serialises posting per run with ``lock_run`` before it reads the ledger,
so no claim can be judged between another poster's write and its commit.
"""

from psycopg.types.json import Jsonb


def lock_run(conn, run_id):
    """Serialise ledger posting for one run for the length of the transaction."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s::text, 0))", (str(run_id),))


def post_calibration(conn, run_id, actor_id, period, gear):
    row = conn.execute(
        """INSERT INTO ledger_entries(run_id, kind, period, gear, actor_id)
        VALUES (%s, 'calibration', %s, %s, %s) RETURNING *""",
        (run_id, period, gear, actor_id),
    ).fetchone()
    return row


def post_claim(conn, run_id, actor_id, observation_id, decision):
    """Record a claim attempt with the decision frozen at posting time."""
    accepted = decision["status"] == "claimable"
    return conn.execute(
        """INSERT INTO ledger_entries(run_id, kind, observation_id, reserve_bay,
            replacement_window_km, basis_models, accepted, reason, actor_id)
        VALUES (%s, 'claim', %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (run_id, observation_id) WHERE kind='claim' AND accepted DO NOTHING
        RETURNING *""",
        (run_id, observation_id, decision["reserve_bay"] if accepted else None,
         decision["replacement_window_km"] if accepted else None,
         Jsonb(decision["basis_models"]), accepted, decision["reason"], actor_id),
    ).fetchone()


def entries(conn, run_id):
    return conn.execute(
        "SELECT * FROM ledger_entries WHERE run_id=%s ORDER BY id", (run_id,),
    ).fetchall()


def claim_for(conn, run_id, observation_id):
    return conn.execute(
        """SELECT * FROM ledger_entries WHERE run_id=%s AND kind='claim'
        AND observation_id=%s AND accepted ORDER BY id LIMIT 1""",
        (run_id, observation_id),
    ).fetchone()
