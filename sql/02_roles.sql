-- Group roles and their privileges (matrix in REQUIRENTS.md). Run after 01_create.sql, as the database owner
-- (neondb_owner on Neon): the owner then holds the groups WITH ADMIN OPTION, which 03_user_management.sql needs.
-- People are login roles inside one group, made with the CLI command adduser. Running this file again is safe.

DO $$
DECLARE
    group_name text;
BEGIN
    FOREACH group_name IN ARRAY ARRAY['admin', 'medical_user', 'developer'] LOOP
        IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = group_name) THEN
            EXECUTE format('CREATE ROLE %I NOLOGIN', group_name);
        END IF;
    END LOOP;
END;
$$;

-- No DELETE on patient or patient_identity: a patient is never removed, only their recordings.
GRANT SELECT, INSERT, UPDATE ON public.patient, public.patient_identity TO admin, medical_user;
GRANT SELECT, INSERT, DELETE ON public.recording, public.seizure_annotation TO admin, medical_user;

GRANT SELECT ON public.patient, public.seizure_annotation TO developer;   -- and nothing at all on patient_identity
-- Not source_uri: the original file name could contain a name
GRANT SELECT (recording_id, patient_id, sha256, duration_s, sample_rate_hz, n_channels, age_years) ON public.recording TO developer;

-- The view runs with its owner's rights and shows no personal data or source_uri, so every group may read it.
GRANT SELECT ON public.window_label TO admin, medical_user, developer;
