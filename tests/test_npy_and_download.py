"""addnpy, removenpy (Hugging Face only) and download (database tables + signal files)."""

from pathlib import Path

import numpy as np
import polars as pl
import psycopg
import pytest

KEY = "test-key-0123456789"


@pytest.fixture
def npy(tmp_path: Path) -> Path:
    np.save(tmp_path / "windows.npy", np.zeros((2, 2, 4), dtype=np.float16))
    return tmp_path / "windows.npy"


def test_developer_adds_and_removes_a_npy_file(run_as, dave, hub, patient, npy):
    run_dave = run_as(*dave)

    assert run_dave(f"addnpy 1 {npy}") == "Uploaded windows.npy as Processed_signals/patient_1.npy.\n"
    assert hub.file("Processed_signals/patient_1.npy").read_bytes() == npy.read_bytes()

    assert run_dave("removenpy 1") == "Deleted Processed_signals/patient_1.npy.\n"
    assert not hub.file("Processed_signals/patient_1.npy").exists()
    assert run_dave("removenpy 1") == "Error: There is no Processed_signals/patient_1.npy on Hugging Face.\n"


def test_medical_users_cannot_change_npy_files(run, hub, patient, npy):
    assert run(f"addnpy 1 {npy}") == "Only admins and developers can add or remove .npy files.\n"
    assert run("removenpy 1") == "Only admins and developers can add or remove .npy files.\n"


def test_npy_mistakes(run_as, dave, hub, patient, npy, tmp_path):
    run_dave = run_as(*dave)
    (tmp_path / "fake.npy").write_text("hello")

    assert run_dave(f"addnpy 9 {npy}") == "There is no patient 9.\n"
    assert run_dave(f"addnpy 1 {tmp_path / 'fake.npy'}").startswith("Can't read")
    assert run_dave("addnpy 1 windows.csv") == "Usage: addnpy <patient id> <file.npy>\n"
    assert not hub.root.exists()   # nothing was uploaded


@pytest.fixture
def data(patient_tables, hub, test_db_url, monkeypatch):
    """Patient 1 (Jane Doe, personal data encrypted) with one recording, one seizure and a signal file."""
    monkeypatch.setenv("TDM_DATA_KEY", KEY)
    with psycopg.connect(test_db_url) as conn:
        conn.execute("INSERT INTO patient (sex, raw_file_path) VALUES ('F', 'raw_signals/patient_1.parquet')")
        conn.execute("INSERT INTO patient_identity (patient_id, name_enc) VALUES (1, pgp_sym_encrypt('Jane Doe', %s))", [KEY])
        conn.execute("INSERT INTO recording (patient_id, source_uri, sha256, duration_s, sample_rate_hz, n_channels, age_years)"
                     " VALUES (1, 'chb01_01.edf', repeat('a', 64), 3600, 256, 23, 11)")
        conn.execute("INSERT INTO seizure_annotation (recording_id, start_s, end_s) VALUES (1, 2996, 3036)")
    hub.file("raw_signals").mkdir(parents=True)
    pl.DataFrame({"record_id": ["patient_1_1"], "file": ["patient_1_1.edf"], "C1": [0.5]}).write_parquet(
        hub.file("raw_signals/patient_1.parquet"), metadata={"tdm.sample_rate_hz.patient_1_1": "256"}
    )


def test_developers_download_without_personal_data(run_as, dave, data, tmp_path, monkeypatch):
    monkeypatch.delenv("TDM_DATA_KEY")   # developers don't need the key
    folder = tmp_path / "out"

    assert run_as(*dave)(f"download {folder}") == \
        f"Downloaded to {folder} (without personal data). Keep it on this computer, never upload it.\n"
    assert pl.read_parquet(folder / "patients.parquet").rows() == [(1, "F", "raw_signals/patient_1.parquet")]
    recordings = pl.read_parquet(folder / "recordings.parquet")
    assert recordings["age_years"].to_list() == [11]
    assert "source_uri" not in recordings.columns   # the original file name could contain a name
    assert pl.read_parquet(folder / "seizures.parquet").select("start_s", "end_s").rows() == [(2996, 3036)]
    assert (folder / "raw_signals" / "patient_1.parquet").exists()


def test_developers_cannot_read_the_original_file_name(run_as, dave, data):
    assert run_as(*dave)("select source_uri from recording;").startswith("Error: permission denied for table recording")


def test_medical_users_download_with_personal_data(run, data, tmp_path):
    folder = tmp_path / "my data"

    assert "(with personal data)" in run(f'download "{folder}"')
    assert pl.read_parquet(folder / "patients.parquet").select("patient_id", "name").rows() == [(1, "Jane Doe")]
    assert pl.read_parquet(folder / "recordings.parquet")["source_uri"].to_list() == ["chb01_01.edf"]


def test_download_with_a_wrong_key(run, data, tmp_path, monkeypatch):
    monkeypatch.setenv("TDM_DATA_KEY", "another-key-0123456")

    assert run(f"download {tmp_path / 'out'}").startswith("Error: Wrong key")
    assert not (tmp_path / "out").exists()
