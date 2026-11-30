-- Sand-ratio gear calibration receipts and garage bay claims.
--
-- Both are ledger entries on a run: a calibration receipt (校表记录) may arrive
-- late and retroactively excludes gear hypotheses for one recording period; a
-- claim (领单) freezes the windows and reserve-bay decision it was posted with.
-- A single monotonic sequence orders them so a claim/calibration race is decided
-- by posting order.
CREATE TYPE ledger_kind AS ENUM ('calibration', 'claim');

CREATE TABLE ledger_entries (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES runs(id),
    kind ledger_kind NOT NULL,
    -- Calibration receipts: the period recalibrated and the gear it used.
    period text,
    gear integer CHECK (gear IN (0, 1)),
    -- Claims: the car, the frozen decision, and whether it was accepted.
    observation_id text,
    reserve_bay boolean,
    replacement_window_km numeric(10, 6) CHECK (replacement_window_km >= 0),
    basis_models jsonb,
    accepted boolean,
    reason text,
    actor_id uuid REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (kind <> 'calibration' OR (period IS NOT NULL AND gear IS NOT NULL
        AND observation_id IS NULL)),
    CHECK (kind <> 'claim' OR (observation_id IS NOT NULL AND accepted IS NOT NULL))
);

CREATE INDEX ledger_by_run ON ledger_entries (run_id, id);
-- A car can be claimed at most once per run; the losing attempt is still
-- recorded (accepted = false) so the race is auditable.
CREATE UNIQUE INDEX ledger_one_claim ON ledger_entries (run_id, observation_id)
    WHERE kind = 'claim' AND accepted;
