-- Stand-in grants for the tables in sql/01_create.sql, used by the tests until sql/02_roles.sql exists
-- (privileges the CLI relies on, see docs/cli-interfaces.md). Replace them with the real file when it exists.

GRANT SELECT, INSERT, UPDATE ON patient, patient_identity TO admin, medical_user;
GRANT SELECT, INSERT, DELETE ON recording, seizure_annotation TO admin, medical_user;
GRANT SELECT ON patient, seizure_annotation TO developer;   -- and nothing at all on patient_identity
-- Not source_uri: the original file name could contain a name
GRANT SELECT (recording_id, patient_id, sha256, duration_s, sample_rate_hz, n_channels, age_years) ON recording TO developer;
