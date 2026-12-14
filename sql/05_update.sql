-- UPDATE examples on the sample data (04_sample_data.sql). Run as the database owner.
-- Everything is undone by the ROLLBACK at the end, so the sample data stays the same and the file can be run again.
-- Refused statements are inside DO blocks that catch the error and print it as a NOTICE, so the script goes on.
-- With the CLI (script sql/05_update.sql) PostgreSQL warns that a transaction is already / no longer in progress: expected,
-- the CLI opens its own transaction around the file.

BEGIN;

-- 1. Correct a seizure annotation: the seizure in recording 2 (chb01_03) ended at 3040 s, not 3036 s.
UPDATE public.seizure_annotation SET end_s = 3040 WHERE recording_id = 2 AND start_s = 2996;

-- 2. Refused: a seizure can't end after its recording (3600 s). Business rule 2, trigger seizure_within_recording.
DO $$
BEGIN
    UPDATE public.seizure_annotation SET end_s = 3700 WHERE recording_id = 2 AND start_s = 2996;
    RAISE EXCEPTION 'the update was not refused';
EXCEPTION WHEN check_violation THEN
    RAISE NOTICE 'Refused as expected: %', SQLERRM;
END;
$$;

-- 3. Record where patient 1's signal file is, once their recordings are on Hugging Face.
UPDATE public.patient SET raw_file_path = 'raw_signals/patient_1.parquet' WHERE patient_id = 1;

SELECT p.patient_id, p.raw_file_path, s.recording_id, s.start_s, s.end_s
FROM public.patient p
JOIN public.recording r USING (patient_id)
JOIN public.seizure_annotation s USING (recording_id)
WHERE p.patient_id = 1
ORDER BY s.recording_id;

ROLLBACK;
