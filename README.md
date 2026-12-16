# trainingDataManager

## Runing the project (macOS)
Create and activate a python virtual envirement (Python 3.11 or newer):
```bash
python -m venv venv
source venv/bin/activate
```
If your Python is older (`python3 --version`), create the environment with uv instead:
```bash
brew install uv
uv venv venv --python 3.12 --seed
source venv/bin/activate
```

Install requirements:
``` bash
pip install -r requirements.txt
```

To connect to the postgre server create a file named `.env` with your credential:
``` bash
# Postgres — your database connection
DATABASE_URL="..."
DATABASE_URL_POOLED="..."
```
(if you dont have those url ask them to the neon ai assistante)

Admins and medical users also need the team's key that encrypts patients' personal data, in the same `.env`:
``` bash
TDM_DATA_KEY="..."
```
Everyone uses the same key: share it privately, never in the repo. Without it the personal data can't be read again, so keep a copy somewhere safe. To make a new one: `python -c "import secrets; print(secrets.token_urlsafe(32))"`. Developers don't need it.

The signal files are on Hugging Face. Put the access tokens in the same `.env` (the write token is needed to add or remove files):
``` bash
HUGGINGFACE_READ_TOKEN="..."
HUGGINGFACE_READ_WRITE_TOKEN="..."
```

## Terminal interface and command prompt

After installing the requirements, install the command once inside the virtual environment.

```bash
pip install -e .
```

Run `tdm ui` for the full-screen terminal interface with clickable controls and keyboard shortcuts. Run `tdm` for the original command prompt. The equivalent module commands are `python -m tdm ui` and `python -m tdm`.

Both use the same PostgreSQL account and file storage. On a new database, complete the setup below in the command prompt first. See [Using the terminal interface](docs/cli.md#using-the-terminal-interface) for the screens and shortcuts.

`tdm` takes the database address from `DATABASE_URL` in `.env`, then asks for your own PostgreSQL username and password (the ones inside the URL are not used). Type `help` to see the commands.

Users are managed inside `tdm` by an admin: `users`, `adduser <name> <group>`, `setgroup <name> <group>`, `removeuser <name>` (groups: `admin`, `medical_user`, `developer`).

Setting up a new database (once):
1. Log in to `tdm` as `neondb_owner` (its password is in the Neon console, under Connect).
2. Type, in this order: `script sql/01_create.sql` (tables, constraints, labeling view), `script sql/02_roles.sql` (groups and their privileges), `script sql/03_user_management.sql` (user functions).
3. Optional sample data: `SET tdm.data_key = '<TDM_DATA_KEY>';` then `script sql/04_sample_data.sql`. `sql/05_update.sql` and `sql/06_delete.sql` show UPDATE and DELETE on it and undo themselves.
4. Make yourself admin: `adduser <your name> admin`. Then log in as yourself from now on.

Admins and medical users add patients with `addpatient`. It asks for the sex (stored as is, for machine learning) and the personal details: name, address, date of birth, hospital number (stored encrypted with `TDM_DATA_KEY`).

Signals:
- `addrecording <patient id> <file.edf>` / `removerecording <recording id>` (admin, medical_user): the recording's details and seizures go to the database, its signal to the patient's parquet file on Hugging Face. Seizures are read from the CHB-MIT summary file next to the .edf (e.g. `chb01-summary.txt`).
- `addnpy <patient id> <file.npy>` / `removenpy <patient id>` (admin, developer): processed files, on Hugging Face only.
- `download [folder]` (everyone, default folder `downloads`): the database tables as parquet files, plus all signal files. Admins and medical users also get the personal data, decrypted. `downloads/` is git-ignored: never upload it.

See [how both interfaces work](docs/cli.md) and [how they use PostgreSQL, EDF conversion and Hugging Face](docs/cli-interfaces.md).

## Running the tests
Some tests need a throwaway PostgreSQL running in Docker. They never touch the Neon database.
```bash
docker compose up -d   # start the test database
pytest
docker compose down    # stop it (its data is deleted)
```
Without Docker those tests are skipped. GitHub runs all the tests on every push, on any branch.
