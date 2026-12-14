# The CLI (`tdm`)

One prompt for everyone: log in with your own PostgreSQL account, then type commands or SQL at `tdm>`. **PostgreSQL decides who may do what**, not the CLI.

Setup: [README](../README.md). What the CLI needs from the database, conversion and Hugging Face: [cli-interfaces.md](cli-interfaces.md).

## Status

| Step | | |
|---|---|---|
| 1–3 | Setup, login, SQL and transactions | done |
| 4 | User management | done |
| 5 | Add patients (personal data encrypted) | done |
| 6 | Add / remove `.edf` recordings | done |
| 7 | Add / remove `.npy` files | done |
| 8 | Download, with or without personal data | done |

Steps 5–8 are tested on stand-in tables (`tests/placeholder_tables.sql`) until the real ones are in `sql/`.

## Commands

| Command | Who |
|---|---|
| SQL ending with `;` (runs as one transaction) | everyone |
| `begin`, `commit`, `rollback`, `savepoint`, `isolation`, `readonly`, `script`, `save`, `whoami`, `users`, `download` | everyone |
| `adduser`, `setgroup`, `removeuser` | admin |
| `addpatient`, `addrecording`, `removerecording` | admin, medical_user |
| `addnpy`, `removenpy` | admin, developer |

`help` lists them all. Prompt: `tdm*>` = in a transaction, `tdm!>` = transaction failed, type `rollback`.

## How it works

- **Login:** address from `DATABASE_URL` in `.env`; username and password typed by each person.
- **SQL:** each line is its own transaction (all saved, or nothing), unless you type `begin`.
- **Users:** `sql/03_user_management.sql` has three functions that run with the owner's rights, callable only by `admin` (needed since PostgreSQL 16).
- **Patients:** sex goes to `patient`; name, address, birth date and hospital number go to `patient_identity`, encrypted with pgcrypto. The key is `TDM_DATA_KEY` in `.env`, shared privately, never in the repo.
- **Recordings:** one transaction. First the database: lock the patient (a second change to the same patient waits), insert the recording (its sha256 is `UNIQUE`, so the same file can't be added twice) and its seizures. All checks run now (`SET CONSTRAINTS ALL IMMEDIATE`), so the commit can't be refused later. Then Hugging Face: download the patient's parquet file, add the signal (`DataProcessor` from `src/utils`), upload it. Then commit. If anything fails, the old file is put back (while the patient is still locked) and the transaction is rolled back.
- **.npy files:** only on Hugging Face. Hugging Face only checks the token, so the CLI asks PostgreSQL whether you are admin or developer.
- **Download:** the tables are read in one read-only snapshot (`REPEATABLE READ READ ONLY`). Personal data is included, decrypted, only if PostgreSQL lets you read `patient_identity`.

## Limits

- If the connection to the database breaks after the upload, the lock is gone too, so the CLI doesn't put the file back (it could undo someone else's work). It says so; Hugging Face keeps every old version of the file.
- Anyone with the Hugging Face write token can change the files directly, and SQL like `delete from recording` doesn't touch them. Use the commands.

## Files

- `src/tdm/`: `__main__.py` (start), `db.py` (connection), `shell.py` (commands), `results.py` (tables, CSV/parquet), `recordings.py` (.edf and parquet files), `hub.py` (Hugging Face)
- `sql/03_user_management.sql`: user functions
- `tests/`: run with `pytest` (needs `docker compose up -d`); tables from `sql/01_create.sql`, stand-in grants in `tests/placeholder_grants.sql`; Hugging Face is faked with a local folder

## Rules

- Never commit `.env` or `downloads/`.
- Create users with `adduser`, not in the Neon console.
