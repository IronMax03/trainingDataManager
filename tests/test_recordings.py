"""addrecording and removerecording: the database and the patient's parquet file change together."""

import hashlib
from decimal import Decimal
from pathlib import Path
from typing import LiteralString

import numpy as np
import polars as pl
import psycopg
import pyedflib
import pytest

from tdm.recordings import add_to_parquet
from utils.DataProcessing import DataProcessor


def write_edf(path: Path, offset: float = 0, seconds: int = 4, rate: int = 8) -> Path:
    """A small .edf file: 2 channels, `seconds` long, `rate` samples per second."""
    path.parent.mkdir(parents=True, exist_ok=True)
    signals = [np.linspace(-50, 50, seconds * rate) + offset + channel for channel in range(2)]
    headers = pyedflib.highlevel.make_signal_headers(["FP1-F7", "F7-T7"], sample_frequency=rate)
    pyedflib.highlevel.write_edf(str(path), signals, headers)
    return path


@pytest.fixture
def edf(tmp_path: Path) -> Path:
    """jane_doe.edf, with a CHB-MIT style summary file next to it that lists one seizure (1 s to 3 s)."""
    (tmp_path / "chb01").mkdir()
    (tmp_path / "chb01" / "chb01-summary.txt").write_text(
        "File Name: jane_doe.edf\nNumber of Seizures in File: 1\n"
        "Seizure Start Time: 1 seconds\nSeizure End Time: 3 seconds\n"
    )
    return write_edf(tmp_path / "chb01" / "jane_doe.edf")


@pytest.fixture
def other_edf(tmp_path: Path) -> Path:
    """A second recording, with no summary file next to it."""
    return write_edf(tmp_path / "other" / "second.edf", offset=5)


@pytest.fixture
def age(monkeypatch):
    """The user answers 11 when asked for the patient's age."""
    monkeypatch.setattr("builtins.input", lambda prompt="": "11")


def query(test_db_url: str, sql: LiteralString) -> list[tuple]:
    with psycopg.connect(test_db_url) as conn:
        return conn.execute(sql).fetchall()


def signal(hub) -> pl.DataFrame | None:
    """Patient 1's parquet file on the (fake) Hugging Face."""
    file = hub.file("raw_signals/patient_1.parquet")
    return pl.read_parquet(file) if file.exists() else None


def test_adding_a_recording(run, hub, patient, edf, age, test_db_url):
    assert run(f"addrecording 1 {edf}") == "Added recording 1 to patient 1 (1 seizure(s)).\n"

    assert query(test_db_url, "SELECT recording_id, patient_id, source_uri, sha256, duration_s, sample_rate_hz,"
                              " n_channels, age_years FROM recording") == [
        (1, 1, "jane_doe.edf", hashlib.sha256(edf.read_bytes()).hexdigest(), Decimal(4), 8, 2, 11)]
    assert query(test_db_url, "SELECT recording_id, start_s, end_s FROM seizure_annotation") == [(1, 1, 3)]
    assert query(test_db_url, "SELECT raw_file_path FROM patient") == [("raw_signals/patient_1.parquet",)]

    rows = signal(hub)
    assert rows is not None
    assert rows.height == 4 * 8
    assert set(rows["record_id"]) == {"patient_1_1"}
    assert set(rows["file"]) == {"patient_1_1.edf"}  # not the original file name


def test_a_second_recording_goes_into_the_same_file(run, hub, patient, edf, other_edf, age):
    run(f"addrecording 1 {edf}")

    assert run(f"addrecording 1 {other_edf}") == \
        "Added recording 2 to patient 1 (no seizure list found next to the file).\n"
    rows = signal(hub)
    assert rows is not None
    assert rows["record_id"].value_counts().sort("record_id").rows() == [("patient_1_1", 32), ("patient_1_2", 32)]


def test_cli_and_bulk_import_give_identical_windows(edf, tmp_path):
    processor = DataProcessor()
    processor.patients_path = tmp_path / "patients.parquet"
    pl.DataFrame({"id": ["chb01"], "sampling_rate": [8]}).write_parquet(processor.patients_path)
    bulk = tmp_path / "bulk.parquet"
    original = processor._load_edf_file(edf, "chb01_03")
    assert isinstance(original, pl.DataFrame)
    original.write_parquet(bulk)

    cli = tmp_path / "patient_42.parquet"
    add_to_parquet(edf, cli, patient_id=42, recording_id=7, sample_rate_hz=8)
    rows = pl.read_parquet(cli)
    assert set(rows["record_id"]) == {"patient_42_7"}
    assert set(rows["file"]) == {"patient_42_7.edf"}
    np.testing.assert_array_equal(np.load(processor.preprocess(cli)), np.load(processor.preprocess(bulk)))


def test_developer_can_preprocess_cli_download(run, run_as, dave, hub, patient, edf, other_edf, age, tmp_path):
    run(f"addrecording 1 {edf}")
    run(f"addrecording 1 {other_edf}")
    folder = tmp_path / "download"
    assert "(without personal data)" in run_as(*dave)(f"download {folder}")
    raw = folder / "raw_signals/patient_1.parquet"

    processor = DataProcessor()
    processor.patients_path = tmp_path / "no-bulk-import.parquet"
    windows = np.load(processor.preprocess(raw))
    assert windows.shape == (8, 2, 8)  # 2 recordings x 4 seconds, 2 channels, 8 Hz
    np.testing.assert_allclose(windows[:4, 0].ravel(), pl.read_parquet(raw)["FP1-F7"][:32].to_numpy())
    np.testing.assert_allclose(windows[4:, 0].ravel(), pl.read_parquet(raw)["FP1-F7"][32:].to_numpy())


def test_old_and_new_cli_recordings_together(run, run_as, dave, hub, patient, edf, other_edf, age, tmp_path):
    run(f"addrecording 1 {edf}")
    raw = hub.file("raw_signals/patient_1.parquet")
    # Restore the old format, with no sampling rate in the Parquet footer.
    pl.read_parquet(raw).with_columns(record_id=pl.lit("1"), file=pl.lit("recording_1.edf")).write_parquet(raw)
    with pytest.raises(ValueError, match="recordings.parquet"):
        DataProcessor().preprocess(raw)

    run(f"addrecording 1 {other_edf}")
    folder = tmp_path / "download"
    run_as(*dave)(f"download {folder}")
    local = folder / "raw_signals/patient_1.parquet"
    assert np.load(DataProcessor().preprocess(local)).shape == (8, 2, 8)

    assert run("removerecording 1") == "Removed recording 1 of patient 1.\n"
    assert set(pl.read_parquet(raw)["record_id"]) == {"patient_1_2"}
    assert np.load(DataProcessor().preprocess(raw)).shape == (4, 2, 8)


def test_multiple_rates_do_not_silently_use_the_first(run, hub, patient, edf, age, tmp_path):
    run(f"addrecording 1 {edf}")
    faster = write_edf(tmp_path / "faster.edf", rate=16)
    run(f"addrecording 1 {faster}")
    raw = hub.file("raw_signals/patient_1.parquet")
    with pytest.raises(ValueError, match="different sampling rates"):
        DataProcessor().preprocess(raw)
    assert not raw.with_suffix(".npy").exists()
    run("removerecording 1")
    assert np.load(DataProcessor().preprocess(raw)).shape == (4, 2, 16)


def test_the_same_file_cannot_be_added_twice(run, hub, patient, edf, age, test_db_url):
    run(f"addrecording 1 {edf}")

    out = run(f"addrecording 1 {edf.rename(edf.with_name('copy.edf'))}")
    assert out.startswith("Error: duplicate key value violates unique constraint")
    assert out.endswith("Rolled back: nothing was saved.\n")
    assert query(test_db_url, "SELECT count(*) FROM recording") == [(1,)]
    rows = signal(hub)
    assert rows is not None and rows.height == 32


def test_nothing_is_saved_if_the_upload_fails(run, hub, patient, edf, age, test_db_url):
    hub.broken = True

    assert run(f"addrecording 1 {edf}") == (
        "Error: Hugging Face can't be reached\n"
        "The file on Hugging Face was put back as it was.\n"
        "Rolled back: nothing was saved.\n"
    )
    assert signal(hub) is None
    assert query(test_db_url, "SELECT count(*) FROM recording") == [(0,)]
    assert query(test_db_url, "SELECT count(*) FROM seizure_annotation") == [(0,)]
    assert query(test_db_url, "SELECT raw_file_path FROM patient") == [(None,)]


def test_unknown_patient(run, hub, patient, edf, age):
    assert run(f"addrecording 9 {edf}") == "Error: There is no patient 9.\nRolled back: nothing was saved.\n"
    assert signal(hub) is None


@pytest.mark.parametrize("line, problem", [
    ("addrecording", "Usage: addrecording <patient id> <file.edf>"),
    ("removerecording ²", "Usage: removerecording <recording id>"),
    ("addrecording one x.edf", "Usage: addrecording <patient id> <file.edf>"),
    ("addrecording 1 notes.txt", "Usage: addrecording <patient id> <file.edf>"),
    ("addrecording 1 missing.edf", "There is no file missing.edf."),
])
def test_mistakes_save_nothing(run, hub, patient, line, problem):
    assert run(line).startswith(problem)


def test_a_file_that_is_not_an_edf(run, hub, patient, tmp_path):
    (tmp_path / "fake.edf").write_text("hello")

    assert run(f"addrecording 1 {tmp_path / 'fake.edf'}").endswith("it isn't a valid .edf file.\n")


@pytest.mark.parametrize("answer", ["eleven", "200"])
def test_a_wrong_age_saves_nothing(run, hub, patient, edf, monkeypatch, test_db_url, answer):
    monkeypatch.setattr("builtins.input", lambda prompt="": answer)

    assert run(f"addrecording 1 {edf}") == "The age must be a whole number from 0 to 120. Nothing was saved.\n"
    assert query(test_db_url, "SELECT count(*) FROM recording") == [(0,)]


def test_developers_cannot_add_or_remove_recordings(run_as, dave, hub, patient, edf, monkeypatch):
    run_dave = run_as(*dave)
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("nothing may be asked"))

    assert run_dave(f"addrecording 1 {edf}") == "Only admins and medical users can add recordings.\n"
    assert run_dave("removerecording 1") == "Only admins and medical users can remove recordings.\n"


def test_it_waits_for_another_change_to_the_same_patient(run, hub, patient, edf, age, test_db_url):
    run("set lock_timeout = '300ms';")   # wait only a moment, then give up

    with psycopg.connect(test_db_url) as other:   # someone else is changing patient 1
        other.execute("SELECT 1 FROM patient WHERE patient_id = 1 FOR UPDATE")
        out = run(f"addrecording 1 {edf}")

    assert out == "Error: canceling statement due to lock timeout\nRolled back: nothing was saved.\n"
    assert signal(hub) is None


def test_it_runs_as_its_own_transaction(run, hub, patient, edf):
    run("begin")

    assert run(f"addrecording 1 {edf}") == \
        "Commit or rollback your transaction first: this command runs as its own transaction.\n"


def test_removing_a_recording(run, hub, patient, edf, other_edf, age, test_db_url):
    run(f"addrecording 1 {edf}")
    run(f"addrecording 1 {other_edf}")

    assert run("removerecording 1") == "Removed recording 1 of patient 1.\n"
    assert query(test_db_url, "SELECT recording_id FROM recording") == [(2,)]
    assert query(test_db_url, "SELECT count(*) FROM seizure_annotation") == [(0,)]   # its seizure went with it
    rows = signal(hub)
    assert rows is not None
    assert set(rows["record_id"]) == {"patient_1_2"}
    path = hub.file("raw_signals/patient_1.parquet")
    assert "tdm.sample_rate_hz.patient_1_1" not in pl.read_parquet_metadata(path)
    assert np.load(DataProcessor().preprocess(path)).shape == (4, 2, 8)


def test_removing_the_last_recording_deletes_the_file(run, hub, patient, edf, age, test_db_url):
    run(f"addrecording 1 {edf}")

    assert run("removerecording 1") == "Removed recording 1 of patient 1.\n"
    assert signal(hub) is None
    assert query(test_db_url, "SELECT raw_file_path FROM patient") == [(None,)]


def test_removing_an_unknown_recording(run, hub, patient):
    assert run("removerecording 5") == "Error: There is no recording 5.\nRolled back: nothing was saved.\n"


@pytest.fixture
def refuse_at_commit(test_db_url):
    """refuse_at_commit() makes PostgreSQL refuse the next COMMIT that adds or removes a recording
    (a check that only runs at commit time), while the connection stays fine."""
    def arm() -> None:
        with psycopg.connect(test_db_url, autocommit=True) as conn:
            conn.execute("CREATE FUNCTION refuse() RETURNS trigger LANGUAGE plpgsql"
                         " AS $$ BEGIN RAISE EXCEPTION 'refused at commit'; END $$")
            conn.execute("CREATE CONSTRAINT TRIGGER refuse AFTER INSERT OR DELETE ON recording"
                         " DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION refuse()")

    yield arm
    with psycopg.connect(test_db_url, autocommit=True) as conn:
        conn.execute("DROP FUNCTION IF EXISTS refuse() CASCADE")


def test_checks_waiting_for_commit_run_before_hugging_face_is_changed(
        run, hub, patient, edf, other_edf, age, refuse_at_commit, test_db_url):
    run(f"addrecording 1 {edf}")
    before = hub.file("raw_signals/patient_1.parquet").read_bytes()
    refuse_at_commit()

    assert run(f"addrecording 1 {other_edf}") == "Error: refused at commit\nRolled back: nothing was saved.\n"
    assert run("removerecording 1") == "Error: refused at commit\nRolled back: nothing was saved.\n"
    assert hub.file("raw_signals/patient_1.parquet").read_bytes() == before
    assert query(test_db_url, "SELECT recording_id FROM recording") == [(1,)]


def test_the_file_is_put_back_while_the_patient_is_still_locked(run, hub, patient, edf, age, test_db_url, monkeypatch):
    """Else someone waiting for patient 1 could add a recording that the put-back then removes."""
    locked = []

    def restore(path, backup):
        with psycopg.connect(test_db_url) as other:
            try:
                other.execute("SELECT 1 FROM patient WHERE patient_id = 1 FOR UPDATE NOWAIT")
                locked.append(False)
            except psycopg.errors.LockNotAvailable:
                locked.append(True)

    monkeypatch.setattr(hub, "restore", restore)
    hub.broken = True

    assert run(f"addrecording 1 {edf}").endswith("Rolled back: nothing was saved.\n")
    assert locked == [True]


def test_a_failed_put_back_is_reported(run, hub, patient, edf, age, monkeypatch):
    def restore(path, backup):
        raise ConnectionError("Hugging Face can't be reached")

    monkeypatch.setattr(hub, "restore", restore)
    hub.broken = True

    assert run(f"addrecording 1 {edf}") == (
        "Error: Hugging Face can't be reached\n"
        "Error: couldn't put the file on Hugging Face back as it was: Hugging Face can't be reached\n"
        "Rolled back in the database, but put the file back by hand (Hugging Face keeps its history).\n"
    )


def test_a_lost_connection_while_committing_is_reported(run, shell, hub, patient, edf, age, test_db_url):
    def connection_breaks():
        with psycopg.connect(test_db_url, autocommit=True) as admin:
            admin.execute("SELECT pg_terminate_backend(%s)", [shell.conn.info.backend_pid])

    hub.after_upload = connection_breaks

    out = run(f"addrecording 1 {edf}")
    assert out.startswith("Lost the connection to the database.")
    assert out.endswith("the database may not have saved it: check before going on (Hugging Face keeps the file's history).\n")


def test_remove_waits_for_another_change_to_the_same_patient(run, hub, patient, edf, other_edf, age, test_db_url):
    run(f"addrecording 1 {edf}")
    run(f"addrecording 1 {other_edf}")
    run("set lock_timeout = '300ms';")

    with psycopg.connect(test_db_url) as other:
        other.execute("SELECT 1 FROM patient WHERE patient_id = 1 FOR UPDATE")
        out = run("removerecording 1")

    assert out == "Error: canceling statement due to lock timeout\nRolled back: nothing was saved.\n"
    assert query(test_db_url, "SELECT count(*) FROM recording") == [(2,)]


def test_remove_refuses_when_the_signal_is_not_in_the_file(run, hub, patient, edf, age, test_db_url):
    run(f"addrecording 1 {edf}")
    file = hub.file("raw_signals/patient_1.parquet")
    pl.read_parquet(file).with_columns(record_id=pl.lit("chb01_01")).write_parquet(file)   # tagged another way

    assert run("removerecording 1") == (
        "Error: The signal of recording 1 isn't in raw_signals/patient_1.parquet on Hugging Face.\n"
        "Rolled back: nothing was saved.\n"
    )
    file.unlink()
    assert run("removerecording 1").startswith("Error: The signal of recording 1 isn't in")
    assert query(test_db_url, "SELECT count(*) FROM recording") == [(1,)]


def test_no_put_back_once_the_connection_is_gone(run, shell, hub, patient, edf, age, test_db_url, monkeypatch):
    """The upload fails and the connection broke meanwhile: the lock is gone, so the file is left alone."""
    def upload_fails_after_the_connection_broke(file, path):
        with psycopg.connect(test_db_url, autocommit=True) as admin:
            admin.execute("SELECT pg_terminate_backend(%s)", [shell.conn.info.backend_pid])
        raise ConnectionError("Hugging Face can't be reached")

    monkeypatch.setattr(hub, "upload", upload_fails_after_the_connection_broke)
    monkeypatch.setattr(hub, "restore", lambda path, backup: pytest.fail("must not put back without the lock"))

    out = run(f"addrecording 1 {edf}")
    assert out.startswith("Error: Hugging Face can't be reached\n")
    assert out.endswith("check before going on (Hugging Face keeps the file's history).\n")


def test_remove_keeps_other_rows_in_the_file(run, hub, patient, edf, age, test_db_url):
    """Rows the database doesn't know (e.g. from a bulk import) stay: the file is only deleted when empty."""
    run(f"addrecording 1 {edf}")
    file = hub.file("raw_signals/patient_1.parquet")
    rows = pl.read_parquet(file)
    pl.concat([rows, rows.head(3).with_columns(record_id=pl.lit("chb01_01"))]).write_parquet(file)

    assert run("removerecording 1") == "Removed recording 1 of patient 1.\n"
    assert pl.read_parquet(file)["record_id"].to_list() == ["chb01_01"] * 3
    assert query(test_db_url, "SELECT raw_file_path FROM patient") == [("raw_signals/patient_1.parquet",)]


def test_a_broken_summary_file(run, hub, patient, edf):
    summary = edf.parent / "chb01-summary.txt"
    summary.write_text(summary.read_text().replace("Seizure End Time: 3 seconds\n", ""))   # a start without an end

    assert run(f"addrecording 1 {edf}") == "Can't read the seizures of jane_doe.edf from the summary file next to it.\n"
