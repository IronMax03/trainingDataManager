# What the CLI needs from the rest of the project

A proposal from Adil (CLI). It lists every table, setting and function the CLI will use, so we can build our parts at the same time. If something doesn't suit your part, change it and tell me, and the CLI will follow.

## Database (PostgreSQL on Neon)

Tables and columns exactly as in the ERD in `REQUIRENTS.md`: `patient`, `patient_identity`, `recording`, `seizure_annotation`.

The CLI relies on:
- `patient.patient_id` and `recording.recording_id` being created by the database (e.g. `GENERATED ALWAYS AS IDENTITY`).
- `recording.sha256` being `UNIQUE`, so the same .edf file can't be added twice.
- `seizure_annotation.recording_id` having `ON DELETE CASCADE`, so removing a recording removes its seizures.
- The personal columns of `patient_identity` being `bytea`, encrypted with pgcrypto: `pgp_sym_encrypt(value, key)` (the date of birth as `YYYY-MM-DD` text). The CLI sends the key with each query, taken from the user's `TDM_DATA_KEY` environment variable. The key is never stored in the database or the repo. `name_enc` is required; the other personal columns may be NULL.
- `patient.raw_file_path` allowing NULL: the CLI adds a patient first and sets the path when their first recording is added.
- `patient.sex` allowing `F`, `M` and `U` (unknown), as in the constraints list of `REQUIRENTS.md`.
- Tables and pgcrypto in the `public` schema: the CLI writes `public.patient`, `public.pgp_sym_encrypt(...)` and so on, so that nobody's own function with the same name can catch the key.
- Privileges the CLI relies on (nobody gets `CREATE` on the database, for the same reason as above):
  - `admin`, `medical_user`: `SELECT, INSERT, UPDATE` on `patient` (UPDATE also locks the patient while a recording is added); `SELECT, INSERT` on `patient_identity`; `SELECT, INSERT, DELETE` on `recording` and `seizure_annotation`.
  - `developer`: `SELECT` on `patient` and `seizure_annotation`, and on `recording` without `source_uri` (the original file name could contain a name): `GRANT SELECT (recording_id, patient_id, sha256, duration_s, sample_rate_hz, n_channels, age_years) ON recording TO developer`. Nothing at all on `patient_identity`.
- `recording.sha256` as `char(64)` (hex), `recording.age_years` as the patient's age at that recording.
- `CREATE EXTENSION pgcrypto` in the create script.
- The SQL being saved in the repo as numbered files in `sql/` (`01_create.sql`, `02_roles.sql`, ...), not only typed into the Neon console. The automated tests run those files to build the same database locally, and the rubric asks for the scripts anyway.

### Users and roles
- Three group roles that can't log in, `admin`, `medical_user` and `developer`, with the privileges from the table in `REQUIRENTS.md`.
- Each person is their own login role and a member of exactly one group. After login, the CLI asks PostgreSQL which group the person is in.
- People are created with SQL (`CREATE ROLE`), not in the Neon console. Users made in the console join `neon_superuser` and get near-admin powers, which would break the developer restrictions.

### Managing users (done: `sql/03_user_management.sql`)
Since PostgreSQL 16 (Neon runs 18), `CREATEROLE` is not inherited from a group. An admin can only put people into `developer` etc. if they hold that group `WITH ADMIN OPTION`, and can only drop users they created themselves.

So `sql/03_user_management.sql` adds three small `SECURITY DEFINER` functions, `create_user(name, password, group)`, `drop_user(name)` and `change_group(name, group)`, with `EXECUTE` granted only to `admin`. They run with the rights of the database owner, only accept the three groups, and refuse to touch the owner, superusers or the caller's own account. PostgreSQL still decides who may manage users, and any admin can manage anyone. The CLI's `adduser`, `removeuser` and `setgroup` call them.

What the roles script needs for this:
- Create the three groups while logged in as `neondb_owner`. The owner then automatically gets `ADMIN OPTION` on them, which the functions need.
- Then run `sql/03_user_management.sql`, also as `neondb_owner`. For example, log in to `tdm` as `neondb_owner` and type `script sql/03_user_management.sql`.
- Make the first admin the same way: as `neondb_owner`, type `adduser <name> admin`.
- Neon only accepts passwords in plain text in `CREATE ROLE` / `ALTER ROLE` (it hashes them itself), so don't pre-hash them.

## Converting .edf files (`src/utils/DataProcessing.py`)

The CLI uses `DataProcessor._load_edf_file` for both the first recording and later ones. The ID follows the bulk importer's `<subject>_<recording>` pattern. For patient 42 and recording 7, the Parquet rows contain `record_id = patient_42_7` and `file = patient_42_7.edf`. Only the temporary copy uses this name. The original filename stays out of the signal file. The final number is the PostgreSQL `recording_id` used by seizures and the `removerecording 7` command.

To convert a downloaded signal after `pip install -e .`, run this in Python from the directory containing `downloads/`:

```python
from utils.DataProcessing import DataProcessor

DataProcessor().preprocess("downloads/raw_signals/patient_42.parquet")
```

Replace 42 with the patient ID. The output is `patient_42.npy` next to the Parquet file. All recordings in one array must have the same sample rate.

- The CLI saves each rate in the Parquet footer (e.g. `tdm.sample_rate_hz.patient_42_7`). This keeps it out of the signal channels.
- For older numeric IDs, keep `recordings.parquet` beside the `raw_signals/` directory from `tdm`'s `download` command. The processor looks up each recording there. The CLI can still remove an older recording by its numeric ID.
- CHB-MIT imports such as `chb01_03` still use the configured `patients.parquet` and the subject ID `chb01`.

Seizures: the CLI reads them from the CHB-MIT summary file next to the .edf (`chb01-summary.txt`), with the same patterns as your `import_seizures`.

Open points:
- The signal is stored as float64; `REQUIRENTS.md` says float16.
- `export_all` and `Interface.addPatient` name files `patient_0.parquet`, `patient_1.parquet`... by position. The CLI names them by the database's `patient_id`, so data imported in bulk should use those IDs too, or it can overwrite a patient's file.
- A patient file still needs matching channel names and order across recordings (some CHB-MIT patients change montage).

## Hugging Face

The CLI uses the same repo, folders (`configs/connections.yaml`) and token names (`HUGGINGFACE_READ_TOKEN`, `HUGGINGFACE_READ_WRITE_TOKEN` in `.env`) as `src/utils/HF_Interface.py`. It has its own small `src/tdm/hub.py`, because it needs a few things `Interface` doesn't do yet: download one file and get its path, delete a file, and treat "file not found" differently from "network down".

Files: `raw_signals/patient_<patient_id>.parquet` and `Processed_signals/patient_<patient_id>.npy`. The CLI refuses to upload if the repo is public.

## Tests

The tests build the database from `sql/01_create.sql`, `02_roles.sql` and `03_user_management.sql`, run as a non-superuser owner like on Neon, and use a local folder instead of Hugging Face.
