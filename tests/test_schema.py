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
