-- Stand-ins for the project's tables, used by the tests until the real ones are in sql/
-- (same columns as the ERD in REQUIRENTS.md). Replace them with the real file when it exists.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE patient (
    patient_id    int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    sex           char(1) NOT NULL CHECK (sex IN ('F', 'M', 'U')),
    raw_file_path text   -- set when the first recording is added
);

CREATE TABLE patient_identity (
    patient_id      int PRIMARY KEY REFERENCES patient ON DELETE CASCADE,
    name_enc        bytea NOT NULL,
    address_enc     bytea,
    birth_date_enc  bytea,
    hospital_no_enc bytea
);

CREATE TABLE recording (
    recording_id   int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    patient_id     int NOT NULL REFERENCES patient,
    source_uri     text NOT NULL,
    sha256         char(64) NOT NULL UNIQUE,
    duration_s     numeric NOT NULL CHECK (duration_s > 0),
    sample_rate_hz int NOT NULL CHECK (sample_rate_hz > 0),
    n_channels     int NOT NULL CHECK (n_channels > 0),
    age_years      int CHECK (age_years BETWEEN 0 AND 120)
);

CREATE TABLE seizure_annotation (
    seizure_id   int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    recording_id int NOT NULL REFERENCES recording ON DELETE CASCADE,
    start_s      numeric NOT NULL,
    end_s        numeric NOT NULL,
    CHECK (start_s < end_s)
);

GRANT SELECT, INSERT, UPDATE ON patient, patient_identity TO admin, medical_user;
GRANT SELECT, INSERT, DELETE ON recording, seizure_annotation TO admin, medical_user;
GRANT SELECT ON patient, seizure_annotation TO developer;   -- and nothing at all on patient_identity
-- Not source_uri: the original file name could contain a name
GRANT SELECT (recording_id, patient_id, sha256, duration_s, sample_rate_hz, n_channels, age_years) ON recording TO developer;
