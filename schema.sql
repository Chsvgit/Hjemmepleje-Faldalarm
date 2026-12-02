-- Kør én gang i en NY database: sundhed_enkel.
BEGIN;
CREATE TABLE measurements (
    id uuid PRIMARY KEY,
    device text NOT NULL CHECK (device IN ('PULSE-01', 'FALL-01')),
    bpm integer CHECK (bpm BETWEEN 1 AND 300),
    created_at timestamptz NOT NULL DEFAULT now(),
    acknowledged boolean NOT NULL DEFAULT false,
    CHECK (device = 'PULSE-01' OR bpm IS NULL)
);
CREATE TABLE lock_log (
    id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    status text NOT NULL CHECK (status IN ('running', 'simulated'))
);
CREATE PROCEDURE acknowledge_fall(event_id uuid)
LANGUAGE SQL AS $$
    UPDATE measurements SET acknowledged=true
    WHERE id=event_id AND device='FALL-01';
$$;
COMMIT;
