"""Keep recording metadata and signal files in sync for both clients."""

import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path

import numpy as np

from tdm.recordings import (
    add_to_parquet,
    edf_info,
    remove_from_parquet,
    seizures_in,
    sha256_of,
)
from tdm.services.session import Problem, Session, first_line, one

ADD_RECORDING = """
INSERT INTO public.recording (patient_id, source_uri, sha256, duration_s, sample_rate_hz, n_channels, age_years)
VALUES (%(patient_id)s, %(source_uri)s, %(sha256)s, %(duration_s)s, %(sample_rate_hz)s, %(n_channels)s, %(age_years)s)
RETURNING recording_id
"""

# Run the checks that would otherwise wait for COMMIT now: once Hugging Face is changed, the commit must not fail
CHECK_NOW = "SET CONSTRAINTS ALL IMMEDIATE"


def lock_patient(session: Session, patient_id: int) -> None:
    if not session.conn.execute("SELECT 1 FROM public.patient WHERE patient_id = %s FOR UPDATE", [patient_id]).fetchone():
        raise Problem(f"There is no patient {patient_id}.")


def add(session: Session, patient_id: int, edf: Path, ask_age: Callable[[], str]) -> str:
    session.require_idle()
    session.require(
        "SELECT has_table_privilege('public.recording', 'INSERT')"
        " AND has_table_privilege('public.seizure_annotation', 'INSERT')"
        " AND has_table_privilege('public.patient', 'UPDATE')",
        "Only admins and medical users can add recordings.",
    )
    if edf.suffix.lower() != ".edf":
        raise Problem("Choose an .edf recording.")
    if not edf.is_file():
        raise Problem(f"There is no file {edf}.")
    try:
        info = edf_info(edf)
    except OSError as error:
        raise Problem(f"Can't read {edf}: it isn't a valid .edf file.") from error
    try:
        seizures = seizures_in(edf)
    except (OSError, ValueError, IndexError) as error:
        raise Problem(f"Can't read the seizures of {edf.name} from the summary file next to it.") from error
    hub = session.hub(write=True)
    answer = ask_age().strip()
    if not answer.isdecimal() or int(answer) > 120:
        raise Problem("The age must be a whole number from 0 to 120. Nothing was saved.")
    age = int(answer)
    recording = {**info, "patient_id": patient_id, "source_uri": edf.name, "sha256": sha256_of(edf), "age_years": age}
    path = hub.raw_path(patient_id)

    with tempfile.TemporaryDirectory() as tmp:
        def steps(undo: list) -> int:
            lock_patient(session, patient_id)
            recording_id = one(session.conn.execute(ADD_RECORDING, recording))[0]
            with session.conn.cursor() as cursor:
                cursor.executemany(
                    "INSERT INTO public.seizure_annotation (recording_id, start_s, end_s) VALUES (%s, %s, %s)",
                    [(recording_id, start, end) for start, end in seizures or []],
                )
            session.conn.execute("UPDATE public.patient SET raw_file_path = %s WHERE patient_id = %s", [path, patient_id])
            session.conn.execute(CHECK_NOW)

            old = hub.download(path, Path(tmp))   # None if the patient has no file yet
            new = Path(tmp) / "new.parquet"
            if old:
                shutil.copyfile(old, new)
            add_to_parquet(edf, new, patient_id, recording_id, info["sample_rate_hz"])
            undo.append(lambda: hub.restore(path, old))
            hub.upload(new, path)
            return recording_id

        recording_id = session.atomic(steps, begin=session.begin_sql("read committed"))


    found = "no seizure list found next to the file" if seizures is None else f"{len(seizures)} seizure(s)"
    return f"Added recording {recording_id} to patient {patient_id} ({found})."


def remove(session: Session, recording_id: int) -> str:
    session.require_idle()
    session.require(
        "SELECT has_table_privilege('public.recording', 'DELETE') AND has_table_privilege('public.patient', 'UPDATE')",
        "Only admins and medical users can remove recordings.",
    )
    hub = session.hub(write=True)

    with tempfile.TemporaryDirectory() as tmp:
        def steps(undo: list) -> int:
            row = session.conn.execute("SELECT patient_id FROM public.recording WHERE recording_id = %s", [recording_id]).fetchone()
            if row:
                lock_patient(session, row[0])
            # ON DELETE CASCADE removes the recording's seizures too
            if not row or not session.conn.execute(
                "DELETE FROM public.recording WHERE recording_id = %s RETURNING 1", [recording_id]
            ).fetchone():
                raise Problem(f"There is no recording {recording_id}.")
            patient_id, path = row[0], hub.raw_path(row[0])
            old = hub.download(path, Path(tmp))
            new = Path(tmp) / "new.parquet"
            removed, left = remove_from_parquet(old, new, patient_id, recording_id) if old else (0, 0)
            if not removed:
                raise Problem(f"The signal of recording {recording_id} isn't in {path} on Hugging Face.")
            if not left:   # nothing else in the file: it is deleted
                session.conn.execute("UPDATE public.patient SET raw_file_path = NULL WHERE patient_id = %s", [patient_id])
            session.conn.execute(CHECK_NOW)

            undo.append(lambda: hub.restore(path, old))
            if left:
                hub.upload(new, path)
            else:
                hub.delete(path)
            return patient_id

        patient_id = session.atomic(steps, begin=session.begin_sql("read committed"))

    return f"Removed recording {recording_id} of patient {patient_id}."


def require_npy_access(session: Session, patient_id: int) -> None:
    session.require(
        "SELECT pg_has_role('admin', 'USAGE') OR pg_has_role('developer', 'USAGE')",
        "Only admins and developers can add or remove .npy files.",
    )
    if not session.conn.execute("SELECT 1 FROM public.patient WHERE patient_id = %s", [patient_id]).fetchone():
        raise Problem(f"There is no patient {patient_id}.")


def upload_npy(session: Session, patient_id: int, npy: Path) -> str:
    require_npy_access(session, patient_id)
    if npy.suffix.lower() != ".npy":
        raise Problem("Choose a .npy file.")
    try:
        np.load(npy, mmap_mode="r")
    except (OSError, ValueError) as problem:
        raise Problem(f"Can't read {npy}: {first_line(problem)}") from problem
    hub = session.hub(write=True)
    hub.upload(npy, hub.npy_path(patient_id))
    return f"Uploaded {npy.name} as {hub.npy_path(patient_id)}."


def remove_npy(session: Session, patient_id: int) -> str:
    require_npy_access(session, patient_id)
    hub = session.hub(write=True)
    hub.delete(hub.npy_path(patient_id))
    return f"Deleted {hub.npy_path(patient_id)}."
