-- Sample data: 3 patients and 7 recordings from the CHB-MIT dataset (Test_Database/raw_data).
-- Clinical values are real (sex and age from SUBJECT-INFO, durations, sample rate, channels and seizure times from
-- the <id>-summary.txt files). Personal data and hashes are made up.
--
-- Run after 01-03, as the database owner, on an empty database. Set the encryption key first, in the same session:
--     SET tdm.data_key = '<the TDM_DATA_KEY everyone uses>';
-- (the key is never written in a file; with the CLI, type the SET line, then: script sql/04_sample_data.sql)

-- Fixed IDs so the UPDATE and DELETE scripts can name rows; the sequences are moved past them at the end.
INSERT INTO public.patient (patient_id, sex) OVERRIDING SYSTEM VALUE VALUES
    (1, 'F'),   -- chb01
    (2, 'M'),   -- chb02
    (3, 'F');   -- chb03

INSERT INTO public.patient_identity (patient_id, name_enc, address_enc, birth_date_enc, hospital_no_enc)
SELECT id,
       public.pgp_sym_encrypt(name, current_setting('tdm.data_key')),
       public.pgp_sym_encrypt(address, current_setting('tdm.data_key')),
       public.pgp_sym_encrypt(birth_date, current_setting('tdm.data_key')),
       public.pgp_sym_encrypt(hospital_no, current_setting('tdm.data_key'))
FROM (VALUES
    (1, 'Alice Martin', '12 Rue des Lilas, Lyon',     '1990-03-14', 'H-0001'),
    (2, 'Bruno Keller', '4 Bahnhofstrasse, Basel',    '1989-07-02', 'H-0002'),
    (3, 'Chloe Dubois', '8 Avenue Foch, Strasbourg', '1992-11-23', NULL)
) AS sample(id, name, address, birth_date, hospital_no);

-- sha256: hash of the file name, standing in for the hash of the file's content
INSERT INTO public.recording (recording_id, patient_id, source_uri, sha256, duration_s, sample_rate_hz, n_channels, age_years)
OVERRIDING SYSTEM VALUE
SELECT id, patient, 'physionet.org/files/chbmit/1.0.0/' || file, encode(sha256(convert_to(file, 'UTF8')), 'hex'), 3600, 256, 23, age
FROM (VALUES
    (1, 1, 'chb01/chb01_01.edf',  11),
    (2, 1, 'chb01/chb01_03.edf',  11),
    (3, 1, 'chb01/chb01_04.edf',  11),
    (4, 2, 'chb02/chb02_01.edf',  11),
    (5, 2, 'chb02/chb02_16+.edf', 11),
    (6, 3, 'chb03/chb03_01.edf',  14),
    (7, 3, 'chb03/chb03_02.edf',  14)
) AS sample(id, patient, file, age);

INSERT INTO public.seizure_annotation (recording_id, start_s, end_s) VALUES
    (2, 2996, 3036),
    (3, 1467, 1494),
    (5, 2972, 3053),
    (6, 362, 414),
    (7, 731, 796);

SELECT setval(pg_get_serial_sequence('public.patient', 'patient_id'), 3);
SELECT setval(pg_get_serial_sequence('public.recording', 'recording_id'), 7);
