-- DELETE examples on the sample data (04_sample_data.sql). Run as the database owner.
-- Everything is undone by the ROLLBACK at the end, so the sample data stays the same and the file can be run again.
-- Refused statements are inside DO blocks that catch the error and print it as a NOTICE, so the script goes on.
-- With the CLI (script sql/06_delete.sql) PostgreSQL warns that a transaction is already / no longer in progress: expected,
-- the CLI opens its own transaction around the file.

BEGIN;

-- 1. Remove recording 7 (chb03_02): its seizure is removed with it (business rule 5, ON DELETE CASCADE).
DELETE FROM public.recording WHERE recording_id = 7;

SELECT count(*) AS seizures_left_for_recording_7 FROM public.seizure_annotation WHERE recording_id = 7;

-- 2. Refused: patient 3 still has a recording (business rule 4, ON DELETE RESTRICT).
DO $$
BEGIN
    DELETE FROM public.patient WHERE patient_id = 3;
    RAISE EXCEPTION 'the delete was not refused';
EXCEPTION WHEN restrict_violation THEN
    RAISE NOTICE 'Refused as expected: %', SQLERRM;
END;
$$;

ROLLBACK;
