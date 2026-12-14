"""Constraints and business rules of sql/01_create.sql."""
import psycopg
import pytest

HASH_A = "a" * 64
HASH_B = "b" * 64


@pytest.fixture
def db(patient_tables, test_db_url: str):
    """Connection to the test database as its owner, with one patient (id 1) and one 3600 s recording (id 1)."""
    with psycopg.connect(test_db_url, autocommit=True) as conn:
        conn.execute("INSERT INTO patient (sex) VALUES ('F')")
        add_recording(conn, HASH_A)
        yield conn


def add_recording(conn: psycopg.Connection, sha256: str, age: int = 11, patient_id: int = 1) -> None:
    conn.execute(
        "INSERT INTO recording (patient_id, source_uri, sha256, duration_s, sample_rate_hz, n_channels, age_years)"
        " VALUES (%s, 'chb01_01.edf', %s, 3600, 256, 23, %s)",
        [patient_id, sha256, age],
    )


def add_seizure(conn: psycopg.Connection, start: float, end: float) -> None:
    conn.execute("INSERT INTO seizure_annotation (recording_id, start_s, end_s) VALUES (1, %s, %s)", [start, end])


def count(conn: psycopg.Connection, table: str) -> int:
    return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def test_same_edf_twice_refused(db):
    with pytest.raises(psycopg.errors.UniqueViolation):
        add_recording(db, HASH_A)


def test_hash_must_be_sha256_hex(db):
    with pytest.raises(psycopg.errors.CheckViolation):
        add_recording(db, "not-a-hash".ljust(64, "x"))


@pytest.mark.parametrize("age", [-1, 121])
def test_age_out_of_range_refused(db, age):
    with pytest.raises(psycopg.errors.CheckViolation):
        add_recording(db, HASH_B, age=age)


def test_sex_must_be_f_m_or_u(db):
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("INSERT INTO patient (sex) VALUES ('X')")
    assert db.execute("INSERT INTO patient DEFAULT VALUES RETURNING sex").fetchone() == ("U",)


def test_seizure_inside_recording_accepted(db):
    add_seizure(db, 2996, 3036)
    assert count(db, "seizure_annotation") == 1


@pytest.mark.parametrize("start, end", [(3036, 2996), (100, 100), (-1, 10)])
def test_seizure_must_start_before_it_ends(db, start, end):
    with pytest.raises(psycopg.errors.CheckViolation):
        add_seizure(db, start, end)


def test_seizure_after_recording_end_refused(db):
    with pytest.raises(psycopg.errors.CheckViolation, match="after the end of recording 1"):
        add_seizure(db, 3590, 3601)


def test_patient_with_recordings_cannot_be_deleted(db):
    with pytest.raises(psycopg.errors.RestrictViolation):
        db.execute("DELETE FROM patient WHERE patient_id = 1")


def test_removing_recording_removes_its_seizures(db):
    add_seizure(db, 10, 20)
    db.execute("DELETE FROM recording WHERE recording_id = 1")
    assert count(db, "seizure_annotation") == 0


def test_removing_patient_removes_identity(db):
    db.execute("DELETE FROM recording")
    db.execute("INSERT INTO patient_identity (patient_id, name_enc) VALUES (1, 'x')")
    db.execute("DELETE FROM patient WHERE patient_id = 1")
    assert count(db, "patient_identity") == 0


def test_one_parquet_file_per_patient(db):
    db.execute("UPDATE patient SET raw_file_path = 'raw_signals/patient_1.parquet'")
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute("INSERT INTO patient (sex, raw_file_path) VALUES ('M', 'raw_signals/patient_1.parquet')")


@pytest.mark.parametrize("column, value", [("duration_s", 0), ("sample_rate_hz", 0), ("n_channels", 0)])
def test_recording_sizes_must_be_positive(db, column, value):
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute(f"UPDATE recording SET {column} = %s WHERE recording_id = 1", [value])


def test_age_may_be_unknown(db):
    db.execute("UPDATE recording SET age_years = NULL WHERE recording_id = 1")


def test_identity_needs_a_name(db):
    with pytest.raises(psycopg.errors.NotNullViolation):
        db.execute("INSERT INTO patient_identity (patient_id, address_enc) VALUES (1, 'x')")


def test_same_seizure_twice_refused(db):
    add_seizure(db, 10, 20)
    with pytest.raises(psycopg.errors.UniqueViolation):
        add_seizure(db, 10, 25)


def test_seizure_moved_past_recording_end_refused(db):
    add_seizure(db, 10, 20)
    with pytest.raises(psycopg.errors.CheckViolation, match="after the end of recording 1"):
        db.execute("UPDATE seizure_annotation SET end_s = 3601")


def test_seizure_moved_to_shorter_recording_refused(db):
    db.execute(
        "INSERT INTO recording (patient_id, source_uri, sha256, duration_s, sample_rate_hz, n_channels)"
        " VALUES (1, 'short.edf', %s, 60, 256, 23)", [HASH_B]
    )
    add_seizure(db, 100, 200)
    with pytest.raises(psycopg.errors.CheckViolation, match="after the end of recording 2"):
        db.execute("UPDATE seizure_annotation SET recording_id = 2")


def windows(db, recording_id: int) -> list[tuple]:
    return db.execute(
        "SELECT window_index, start_s, end_s, is_seizure FROM window_label WHERE recording_id = %s ORDER BY 1", [recording_id]
    ).fetchall()


def test_window_label_drops_the_incomplete_last_window(db):
    db.execute(
        "INSERT INTO recording (patient_id, source_uri, sha256, duration_s, sample_rate_hz, n_channels)"
        " VALUES (1, 'short.edf', %s, 3.5, 256, 23)", [HASH_B]
    )
    assert windows(db, 2) == [(0, 0, 1, False), (1, 1, 2, False), (2, 2, 3, False)]


def test_window_label_marks_every_window_a_seizure_touches(db):
    add_seizure(db, 2.5, 2.7)   # inside one window
    add_seizure(db, 5, 7)       # exactly two windows: 5 and 6, not 4 or 7
    seizure_windows = [w for (w, _, _, is_seizure) in windows(db, 1) if is_seizure]
    assert seizure_windows == [2, 5, 6]


def test_window_label_follows_the_tables(db):
    add_seizure(db, 0, 1)
    db.execute("DELETE FROM recording WHERE recording_id = 1")
    assert windows(db, 1) == []
