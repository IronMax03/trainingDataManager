"""The scripts in sql/ run in order on the test database: roles, sample data, the labeling view, UPDATE and DELETE."""
from pathlib import Path

import psycopg
import pytest

SQL_DIR = Path(__file__).parent.parent / "sql"
KEY = "sample-key-for-tests-only"


@pytest.fixture
def owner(groups, test_db_url: str):
    """Connection as tdm_owner (the database owner) after 01-04 ran. Gives (connection, notices)."""
    notices = []
    with psycopg.connect(test_db_url, user="tdm_owner", password="owner-pw", autocommit=True) as conn:
        conn.add_notice_handler(lambda notice: notices.append(notice.message_primary))
        conn.execute("SELECT set_config('tdm.data_key', %s, false)", [KEY])
        run_script(conn, "04_sample_data.sql")
        yield conn, notices


def run_script(conn: psycopg.Connection, name: str) -> None:
    conn.execute((SQL_DIR / name).read_text())


def rows(conn: psycopg.Connection, query: str) -> list[tuple]:
    return conn.execute(query).fetchall()


def snapshot(conn: psycopg.Connection) -> list[list[tuple]]:
    return [rows(conn, f"SELECT * FROM {t} ORDER BY 1") for t in ("patient", "recording", "seizure_annotation")]


def test_sample_data(owner):
    conn, _ = owner
    assert rows(conn, "SELECT count(*) FROM patient") == [(3,)]
    assert rows(conn, "SELECT count(*) FROM recording") == [(7,)]
    assert rows(conn, "SELECT count(*) FROM seizure_annotation") == [(5,)]
    # personal data is stored encrypted and comes back with the key
    assert rows(conn, f"SELECT pgp_sym_decrypt(name_enc, '{KEY}') FROM patient_identity WHERE patient_id = 2") == [("Bruno Keller",)]
    assert b"Bruno" not in rows(conn, "SELECT name_enc FROM patient_identity WHERE patient_id = 2")[0][0]


def test_new_rows_get_ids_after_the_sample_ones(owner):
    conn, _ = owner
    assert rows(conn, "INSERT INTO patient (sex) VALUES ('U') RETURNING patient_id") == [(4,)]


def test_window_labels(owner):
    conn, _ = owner
    assert rows(conn, "SELECT count(*) FROM window_label WHERE recording_id = 2") == [(3600,)]
    # recording 2 has one seizure from 2996 s to 3036 s: windows 2996..3035 overlap it, the ones around don't
    assert rows(conn, "SELECT min(window_index), max(window_index), count(*) FROM window_label WHERE recording_id = 2 AND is_seizure") == [(2996, 3035, 40)]
    assert rows(conn, "SELECT count(*) FROM window_label WHERE recording_id = 1 AND is_seizure") == [(0,)]


def test_update_and_delete_scripts_change_nothing(owner):
    conn, notices = owner
    before = snapshot(conn)

    run_script(conn, "05_update.sql")
    run_script(conn, "06_delete.sql")

    assert snapshot(conn) == before   # both end with ROLLBACK
    refused = [n for n in notices if n.startswith("Refused as expected")]
    assert len(refused) == 2
    assert "after the end of recording 2" in refused[0]
    assert "violates RESTRICT setting" in refused[1]


def test_roles_script_can_run_again(owner):
    conn, _ = owner
    run_script(conn, "02_roles.sql")


def test_developer_sees_labels_but_not_personal_data(owner, dave, test_db_url: str):
    with psycopg.connect(test_db_url, user=dave[0], password=dave[1], autocommit=True) as conn:
        assert rows(conn, "SELECT count(*) FROM window_label WHERE is_seizure") == [(40 + 27 + 81 + 52 + 65,)]
        assert rows(conn, "SELECT count(*) FROM recording") == [(7,)]
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT source_uri FROM recording")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT patient_id FROM patient_identity")


def test_sample_data_needs_the_key(groups, test_db_url: str):
    with psycopg.connect(test_db_url, user="tdm_owner", password="owner-pw", autocommit=True) as conn:
        with pytest.raises(psycopg.errors.UndefinedObject, match="tdm.data_key"):
            run_script(conn, "04_sample_data.sql")
        assert rows(conn, "SELECT count(*) FROM patient") == [(0,)]   # the file runs as one transaction


def test_sample_data_matches_the_chb_mit_files(owner):
    """Seizures, sex and age in 04_sample_data.sql are the ones in Test_Database/raw_data."""
    import polars as pl

    from utils.DataProcessing import DataProcessor

    conn, _ = owner
    raw = Path(__file__).parent.parent / "Test_Database" / "raw_data"
    files = dict(rows(conn, "SELECT recording_id, split_part(source_uri, '/', -1) FROM recording"))
    stored = sorted((files[r].removesuffix(".edf"), int(s), int(e)) for r, s, e in rows(conn, "SELECT recording_id, start_s, end_s FROM seizure_annotation"))
    in_files = DataProcessor().import_seizures(raw).filter(pl.col("record_id").is_in([f.removesuffix(".edf") for f in files.values()]))
    assert stored == sorted(in_files.rows())

    subjects = pl.read_csv(raw / "SUBJECT-INFO", separator="\t").drop_nulls()   # the file has a blank line
    expected = {(case.strip(), sex.strip(), age) for case, sex, age in subjects.rows()}
    stored = {(f[:5], sex, age) for f, sex, age in rows(conn,
        "SELECT split_part(source_uri, '/', -1), sex, age_years FROM recording JOIN patient USING (patient_id)")}
    assert stored == expected
