-- Tables and constraints (ERD in REQUIRENTS.md). Run first, as the database owner (neondb_owner on Neon).
-- The database holds metadata only: signal values live in the parquet files on Hugging Face.
--
-- Business rules, each enforced by a constraint:
--   1. The same .edf file can't be added twice                   -> recording.sha256 UNIQUE
--   2. A seizure starts before it ends, inside its recording      -> CHECK (start_s < end_s) + trigger seizure_within_recording
--   3. Age at a recording is between 0 and 120 years              -> CHECK on recording.age_years
--   4. A patient with recordings can't be deleted (their signal
--      file must be removed first)                                -> recording.patient_id ON DELETE RESTRICT
--   5. Removing a recording removes its seizures                  -> seizure_annotation.recording_id ON DELETE CASCADE
--   6. One raw parquet file per patient                           -> patient.raw_file_path UNIQUE

CREATE EXTENSION IF NOT EXISTS pgcrypto;   -- pgp_sym_encrypt for the personal columns


CREATE TABLE public.patient (
    patient_id    int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,   -- pseudonymous ID
    sex           char(1) NOT NULL DEFAULT 'U' CHECK (sex IN ('F', 'M', 'U')),   -- U = unknown
    raw_file_path text UNIQUE   -- NULL until the first recording is added
);

-- Personal data, 1:1 with patient. Every column is encrypted with pgp_sym_encrypt; the key never reaches the DB at rest.
CREATE TABLE public.patient_identity (
    patient_id      int PRIMARY KEY REFERENCES public.patient ON DELETE CASCADE ON UPDATE CASCADE,
    name_enc        bytea NOT NULL,
    address_enc     bytea,
    birth_date_enc  bytea,   -- YYYY-MM-DD before encryption
    hospital_no_enc bytea
);

CREATE TABLE public.recording (
    recording_id   int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    patient_id     int NOT NULL REFERENCES public.patient ON DELETE RESTRICT ON UPDATE CASCADE,
    source_uri     text NOT NULL,   -- where the .edf came from
    sha256         char(64) NOT NULL UNIQUE CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    duration_s     numeric(10, 3) NOT NULL CHECK (duration_s > 0),
    sample_rate_hz int NOT NULL CHECK (sample_rate_hz > 0),
    n_channels     int NOT NULL CHECK (n_channels > 0),
    age_years      int CHECK (age_years BETWEEN 0 AND 120)   -- clinical: age at this recording, NULL if unknown
);
CREATE INDEX ON public.recording (patient_id);   -- FK lookups: a patient's recordings

CREATE TABLE public.seizure_annotation (
    seizure_id   int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    recording_id int NOT NULL REFERENCES public.recording ON DELETE CASCADE ON UPDATE CASCADE,
    start_s      numeric(10, 3) NOT NULL CHECK (start_s >= 0),
    end_s        numeric(10, 3) NOT NULL,
    CHECK (start_s < end_s),
    UNIQUE (recording_id, start_s)   -- the same seizure can't be stored twice
);


-- Rule 2, second half: a CHECK can't look at another table, so a trigger compares end_s with the recording's duration.
-- shortcut: only checked when a seizure is written, not when recording.duration_s is lowered later; add a trigger on recording if durations ever change.
CREATE FUNCTION public.seizure_within_recording() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    duration numeric;
BEGIN
    SELECT duration_s INTO duration FROM public.recording WHERE recording_id = NEW.recording_id;
    IF NEW.end_s > duration THEN
        RAISE EXCEPTION 'seizure ends at % s, after the end of recording % (% s)', NEW.end_s, NEW.recording_id, duration
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER seizure_within_recording
BEFORE INSERT OR UPDATE OF recording_id, end_s ON public.seizure_annotation
FOR EACH ROW EXECUTE FUNCTION public.seizure_within_recording();


-- Labels for training: each recording cut into 1 s windows, one row per window, is_seizure if the window overlaps any
-- seizure. Same windows as DefaultPreprocess (src/utils/Process.py): the trailing incomplete window is dropped.
-- shortcut: window length fixed at 1 s here; keep it equal to windows_sizes in configs/DataProcessor.yaml.
CREATE VIEW public.window_label AS
SELECT r.recording_id,
       r.patient_id,
       w.window_index,
       w.window_index     AS start_s,
       w.window_index + 1 AS end_s,
       EXISTS (
           SELECT 1 FROM public.seizure_annotation s
           WHERE s.recording_id = r.recording_id
             AND s.start_s < w.window_index + 1
             AND s.end_s > w.window_index
       ) AS is_seizure
FROM public.recording r
CROSS JOIN LATERAL generate_series(0, floor(r.duration_s)::int - 1) AS w(window_index);
