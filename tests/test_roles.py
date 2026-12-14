"""The privileges sql/02_roles.sql and 03_user_management.sql give each group: the matrix in REQUIRENTS.md."""
import psycopg
import pytest

ALL = ["SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"]
STAFF = {   # admin and medical_user
    "patient": {"SELECT", "INSERT", "UPDATE"},
    "patient_identity": {"SELECT", "INSERT", "UPDATE"},
    "recording": {"SELECT", "INSERT", "DELETE"},
    "seizure_annotation": {"SELECT", "INSERT", "DELETE"},
    "window_label": {"SELECT"},
}
EXPECTED = {
    "admin": STAFF,
    "medical_user": STAFF,
    "developer": {
        "patient": {"SELECT"},
        "patient_identity": set(),
        "recording": set(),   # only some columns, checked below
        "seizure_annotation": {"SELECT"},
        "window_label": {"SELECT"},
    },
}
USER_FUNCTIONS = ["create_user(text, text, text)", "drop_user(text)", "change_group(text, text)"]


@pytest.fixture
def db(groups, test_db_url: str):
    with psycopg.connect(test_db_url, autocommit=True) as conn:
        yield conn


@pytest.mark.parametrize("group", EXPECTED)
def test_table_privileges(db, group):
    granted = {
        table: {p for p in ALL if db.execute("SELECT has_table_privilege(%s, %s, %s)", [group, f"public.{table}", p]).fetchone()[0]}
        for table in EXPECTED[group]
    }
    assert granted == EXPECTED[group]


def test_developer_reads_recording_without_source_uri(db):
    columns = [name for (name,) in db.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'recording' ORDER BY ordinal_position"
    )]
    readable = [c for c in columns if db.execute("SELECT has_column_privilege('developer', 'public.recording', %s, 'SELECT')", [c]).fetchone()[0]]
    assert readable == [c for c in columns if c != "source_uri"]


def test_developer_has_nothing_on_patient_identity(db):
    for privilege in ["SELECT", "INSERT", "UPDATE", "REFERENCES"]:
        assert not db.execute(
            "SELECT has_any_column_privilege('developer', 'public.patient_identity', %s)", [privilege]
        ).fetchone()[0]


@pytest.mark.parametrize("group, allowed", [("admin", True), ("medical_user", False), ("developer", False)])
def test_only_admin_may_call_user_functions(db, group, allowed):
    for function in USER_FUNCTIONS:
        assert db.execute("SELECT has_function_privilege(%s, %s, 'EXECUTE')", [group, f"public.{function}"]).fetchone()[0] is allowed


def test_groups_cannot_log_in(db):
    assert db.execute(
        "SELECT rolname, rolcanlogin FROM pg_roles WHERE rolname IN ('admin', 'medical_user', 'developer') ORDER BY 1"
    ).fetchall() == [("admin", False), ("developer", False), ("medical_user", False)]
