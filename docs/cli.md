# Training Data Manager in the terminal

Run `tdm` for the `tdm>` prompt or `tdm ui` for the full-screen interface. Log in with your own PostgreSQL account. PostgreSQL enforces the permissions in both interfaces.

Setup: [README](../README.md). What the CLI needs from the database, conversion and Hugging Face: [cli-interfaces.md](cli-interfaces.md).

## Using the terminal interface

Start with a terminal at least 80 columns wide and 24 lines tall. Use the mouse in terminals that support mouse reporting. You can also use Tab, Shift+Tab, the arrow keys and Enter. Esc closes a form or returns from a patient to the list.

| Screen | What to do |
|---|---|
| Sign in | Enter your PostgreSQL username and password. The address comes from `DATABASE_URL`. |
| 1 Dashboard | See totals, the percentage of one-second windows with seizures and the 20 newest recordings by ID. Open a recording's patient or download the dataset into a new or empty local folder. |
| 2 Patients | Filter by ID and open a row. Review recordings and seizure intervals. Admins and medical users can register patients, explicitly reveal personal details and add or remove EDF recordings. Admins and developers can upload, replace or remove processed NPY files. |
| 3 SQL Console | Edit the example query or load a local SQL file. Ctrl+R runs the entire editor. Results show 200 rows per page. Export writes every row of the last result table to a new CSV or Parquet file. |
| 4 Users | View the project accounts. Admins can create accounts, change roles and remove other users. |

Press 1–4 outside text fields to switch tabs, or F1–F4. F5 refreshes the current data view. Use Q outside text fields or Ctrl+Q to quit. The interface asks before discarding an open transaction.

A successful SQL run saves changes automatically unless you open a transaction with **Begin** or explicit SQL. Use **Savepoint** and **Rollback to** to undo part of a transaction. Commit or roll back before switching tabs. **Options** controls isolation and read-only mode for new database transactions in this session. File storage is separate. Use the patient screen for changes involving signals.

Both interfaces work on the configured database and file repository. A dataset download by an admin or medical user includes decrypted personal data. Keep downloads and exports private.

## Status

| Step | | |
|---|---|---|
| 1–3 | Setup, login, SQL and transactions | done |
| 4 | User management | done |
| 5 | Add patients (personal data encrypted) | done |
| 6 | Add / remove `.edf` recordings | done |
| 7 | Add / remove `.npy` files | done |
| 8 | Download, with or without personal data | done |

Steps 5–8 are tested on the database built by `sql/01_create.sql`, `02_roles.sql` and `03_user_management.sql`.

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

- `src/tdm/ui/` contains the Textual screens, forms and terminal styles. The prompt starts without importing Textual.
- `src/tdm/services/` contains the shared database session, permissions checks, user and patient operations, signal updates, downloads and summary queries.

- `src/tdm/`: `__main__.py` (start), `db.py` (connection), `shell.py` (commands), `results.py` (tables, CSV/parquet), `recordings.py` (.edf and parquet files), `hub.py` (Hugging Face)
- `sql/03_user_management.sql`: user functions
- `tests/`: run with `pytest` (needs `docker compose up -d`); database built from the scripts in `sql/`; Hugging Face is faked with a local folder

## Rules

- Never commit `.env` or `downloads/`.
- Create users with `adduser`, not in the Neon console.
