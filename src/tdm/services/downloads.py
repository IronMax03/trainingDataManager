"""Export a single database snapshot, then download signal files."""

from pathlib import Path

import polars as pl

from tdm.results import to_table
from tdm.services.patients import PATIENTS, PATIENTS_WITH_PERSONAL_DATA, data_key
from tdm.services.session import Problem, Session, one

RECORDINGS = "SELECT * FROM public.recording ORDER BY recording_id"
# Without source_uri: the original file name could contain a name, so developers can't read that column
RECORDINGS_CLINICAL = (
    "SELECT recording_id, patient_id, sha256, duration_s, sample_rate_hz, n_channels, age_years"
    " FROM public.recording ORDER BY recording_id"
)


def includes_identity(session: Session) -> bool:
    return one(session.conn.execute("SELECT has_table_privilege('public.patient_identity', 'SELECT')"))[0]


def download(session: Session, folder: Path, *, expected_private: bool | None = None) -> str:
    session.require_idle()
    private = includes_identity(session)
    if expected_private is not None and private != expected_private:
        raise Problem("Your permissions changed. Check your access and restart the download.")
    key = data_key() if private else None
    hub = session.hub()

    def read_tables(undo: list) -> dict[str, pl.DataFrame]:
        patients = session.conn.execute(PATIENTS_WITH_PERSONAL_DATA, {"key": key}) if private else session.conn.execute(PATIENTS)
        return {
            "patients": to_table(patients),
            "recordings": to_table(session.conn.execute(RECORDINGS if private else RECORDINGS_CLINICAL)),
            "seizures": to_table(session.conn.execute("SELECT * FROM public.seizure_annotation ORDER BY seizure_id")),
        }

    # One read-only snapshot: the tables as they all were at the same moment, even if others change them meanwhile
    tables = session.atomic(read_tables, begin="BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")

    folder.mkdir(parents=True, exist_ok=True)
    for name, table in tables.items():
        table.write_parquet(folder / f"{name}.parquet")
    hub.download_signals(folder)
    personal = "with" if private else "without"
    return f"Downloaded to {folder} ({personal} personal data). Keep it on this computer, never upload it."
