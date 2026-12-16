"""Exercise the actual terminal screens with PostgreSQL and the offline file fixture."""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

import numpy as np
import polars as pl
from textual.widgets import DataTable, Input, Select, Static, TextArea

from tdm.ui.app import TrainingDataApp, Workspace
from tdm.ui.dashboard import Dashboard
from tdm.ui.users import Users


async def settle(pilot):
    await pilot.pause()
    await pilot.app.workers.wait_for_complete()
    await pilot.pause()


async def click(pilot, name):
    # Wait for the previous click animation before pressing the same button again.
    control = pilot.app.screen.query_one("#" + name)
    if control.has_class("-active"):
        await pilot.pause(control.active_effect_duration)
    assert await pilot.click("#" + name, offset=(2, 0)), name
    await settle(pilot)


async def submit(pilot, **values):
    for field, value in values.items():
        widget = pilot.app.screen.query_one("#" + field)
        if isinstance(widget, Select):
            widget.value = value
        else:
            widget.value = str(value)
    await click(pilot, "submit")


@asynccontextmanager
async def signed_in(account):
    app = TrainingDataApp()
    async with app.run_test(size=(80, 24)) as pilot:
        app.query_one("#username", Input).value = account[0]
        await pilot.press("enter")
        assert app.focused is app.query_one("#password")
        app.query_one("#password", Input).value = account[1]
        await pilot.press("enter")
        await settle(pilot)
        assert isinstance(app.screen, Workspace)
        assert app.screen.current == "dashboard"
        assert not app.screen.query_one("#status", Static).content
        yield app.screen, pilot
    assert app.session and app.session.conn.closed


def test_ui_entrypoint(monkeypatch):
    from tdm.__main__ import main
    opened = []
    monkeypatch.setattr("sys.argv", ["tdm", "ui"])
    monkeypatch.setattr(TrainingDataApp, "run", lambda self: opened.append(self))
    assert main() == 0
    assert len(opened) == 1


def test_bad_login(alice):
    async def run():
        app = TrainingDataApp()
        async with app.run_test() as pilot:
            app.query_one("#username", Input).value = alice[0]
            password = app.query_one("#password", Input)
            assert password.password
            password.value = "incorrect"
            await click(pilot, "sign-in")
            assert password.value == ""
            assert app.query_one("#login-error", Static).content == "Wrong username or password."
            assert not app.session

    asyncio.run(run())


def test_medical_registration_and_explicit_identity(alice, monkeypatch, run):
    monkeypatch.setenv("TDM_DATA_KEY", "test-only-patient-key")

    async def flow():
        async with signed_in(alice) as (screen, pilot):
            assert not screen.query("#upload-npy, #add-user")
            await click(pilot, "quick-add")
            await submit(pilot, sex="F", name="Example", birth_date="wrong")
            assert "YYYY-MM-DD" in str(pilot.app.screen.query_one("#validation", Static).content)
            await submit(pilot, birth_date="2010-01-01")
            assert screen.current == "details"
            assert screen.patient_id == 1
            await click(pilot, "identity")
            assert "Example" in pilot.app.screen.note
            await pilot.press("escape", "escape")
            await settle(pilot)
            assert screen.current == "patients"
            await pilot.click("#search")
            await pilot.press("9")
            assert screen.query_one("#people", DataTable).row_count == 0
            await pilot.press("backspace", "1", "enter")
            await settle(pilot)
            assert screen.current == "details"

    asyncio.run(flow())
    assert "Example" not in run("SELECT * FROM patient_identity;")


def test_developer_files_and_download(dave, patient, hub, tmp_path: Path):
    npy = tmp_path / "processed.npy"
    np.save(npy, np.arange(10))
    remote = hub.file(hub.npy_path(patient))
    folder = tmp_path / "download"

    async def flow():
        async with signed_in(dave) as (screen, pilot):
            assert not screen.query("#quick-add, #add-patient, #identity, #add-edf, #remove-edf, #add-user")
            await pilot.press("2")
            await settle(pilot)
            await pilot.press("enter")
            await settle(pilot)
            assert screen.current == "details"
            await click(pilot, "upload-npy")
            await submit(pilot, path=npy)
            assert remote.read_bytes() == npy.read_bytes()
            await click(pilot, "tab-dashboard")
            await click(pilot, "download")
            assert "excluded" in pilot.app.screen.note
            await submit(pilot, folder=folder)
            assert "name" not in pl.read_parquet(folder / "patients.parquet").columns
            assert (folder / hub.npy_path(patient)).exists()
            await click(pilot, "tab-patients")
            await click(pilot, "open-patient")
            await click(pilot, "remove-npy")
            await click(pilot, "cancel")
            assert remote.exists()
            await click(pilot, "remove-npy")
            await submit(pilot)
            assert not remote.exists()

    asyncio.run(flow())


def test_edf_and_window_labels(alice, patient, hub, tmp_path: Path):
    from test_recordings import write_edf
    edf = write_edf(tmp_path / "chb01" / "demo.edf")
    edf.with_name("chb01-summary.txt").write_text(
        "File Name: demo.edf\nNumber of Seizures in File: 1\n"
        "Seizure Start Time: 1 seconds\nSeizure End Time: 3 seconds\n"
    )
    remote = hub.file(hub.raw_path(patient))

    async def flow():
        async with signed_in(alice) as (screen, pilot):
            await click(pilot, "tab-patients")
            assert await pilot.click("#people", offset=(3, 1))
            await settle(pilot)
            await click(pilot, "add-edf")
            await submit(pilot, path=edf, age="11")
            assert set(pl.read_parquet(remote)["record_id"]) == {"patient_1_1"}
            assert str(screen.query_one("#annotations", DataTable).get_row_at(0)[0]) == "#001"
            await click(pilot, "tab-dashboard")
            panel = screen.query_one(Dashboard)
            assert (panel.total, panel.positive) == (4, 2)
            assert panel.recent[0].seizures == 1
            await click(pilot, "open-recent")
            await click(pilot, "remove-edf")
            await submit(pilot)
            assert not remote.exists()

    asyncio.run(flow())


def test_manage_users(ada):
    async def flow():
        async with signed_in(ada) as (screen, pilot):
            await click(pilot, "tab-users")
            users = screen.query_one(Users)
            assert screen.query_one("#remove-user").disabled
            await click(pilot, "add-user")
            await submit(pilot, user="demo", **{"new-password": "demo-pw", "repeat": "demo-pw"})
            assert ("demo", "developer") in users.rows
            await pilot.press("down")
            await click(pilot, "change-role")
            await submit(pilot, role="medical_user")
            assert ("demo", "medical_user") in users.rows
            await pilot.press("down")
            await click(pilot, "remove-user")
            await submit(pilot)
            assert users.rows == [("ada", "admin")]

    asyncio.run(flow())


async def sql(screen, pilot, statement):
    editor = screen.query_one(TextArea)
    editor.load_text(statement)
    editor.focus()
    await pilot.press("ctrl+r")
    await settle(pilot)


def test_sql_transactions_and_recovery(alice, numbers):
    async def flow():
        async with signed_in(alice) as (screen, pilot):
            await click(pilot, "tab-sql")
            await click(pilot, "begin")
            await sql(screen, pilot, "INSERT INTO numbers VALUES (1)")
            assert numbers() == []
            await click(pilot, "savepoint")
            await submit(pilot, point="first")
            await sql(screen, pilot, "INSERT INTO numbers VALUES (2)")
            await sql(screen, pilot, "SELECT 1 / 0")
            assert screen.query_one("#commit").disabled
            assert "division by zero" in str(screen.query_one("#status", Static).content)
            await click(pilot, "tab-patients")
            assert screen.current == "sql"
            await click(pilot, "rollback-to")
            await submit(pilot, point="first")
            await click(pilot, "commit")
            assert numbers() == [1]
            await sql(screen, pilot, "BEGIN; INSERT INTO numbers VALUES (3);")
            assert numbers() == [1]
            await pilot.press("ctrl+q")
            await click(pilot, "cancel")
            assert screen.session.in_transaction()
            await click(pilot, "rollback")
            assert numbers() == [1]
            await click(pilot, "options")
            await submit(pilot, isolation="serializable", access="read only")
            await sql(screen, pilot, "INSERT INTO numbers VALUES (4)")
            assert "read-only" in str(screen.query_one("#status", Static).content)
            assert numbers() == [1]

    asyncio.run(flow())


def test_sql_file_paging_and_export(dave, tmp_path: Path):
    path = tmp_path / "query.sql"
    path.write_text("SELECT 0;\nSELECT generate_series(1, 201) AS n;")

    async def flow():
        async with signed_in(dave) as (screen, pilot):
            await click(pilot, "tab-sql")
            grid = screen.query_one("#results", DataTable)
            await click(pilot, "load-sql")
            await submit(pilot, path=path)
            assert grid.row_count == 0
            await click(pilot, "run")
            assert grid.row_count == 200
            await click(pilot, "next")
            assert str(grid.get_row_at(0)[0]) == "201"
            await click(pilot, "previous")
            assert grid.row_count == 200
            for suffix in ("csv", "parquet"):
                output = path.with_suffix("." + suffix)
                await click(pilot, "export")
                await submit(pilot, path=output)
                table = pl.read_csv(output) if suffix == "csv" else pl.read_parquet(output)
                assert table["n"].to_list() == list(range(1, 202))
            await sql(screen, pilot, "SELECT * FROM patient_identity")
            assert "permission denied" in str(screen.query_one("#status", Static).content)
            assert grid.row_count == 0
            assert screen.query_one("#export").disabled

    asyncio.run(flow())


def test_cancel_query_and_quit_with_open_transaction(alice, numbers):
    async def flow():
        async with signed_in(alice) as (screen, pilot):
            await click(pilot, "tab-sql")
            screen.query_one(TextArea).load_text("SELECT pg_sleep(5)")
            await pilot.press("ctrl+r")
            await pilot.pause()
            assert screen.busy
            await click(pilot, "stop")
            assert not screen.busy
            assert "cancel" in str(screen.query_one("#status", Static).content).lower()
            await click(pilot, "begin")
            await sql(screen, pilot, "INSERT INTO numbers VALUES (7)")
            assert screen.session.in_transaction()
            await click(pilot, "quit")
            assert "lost" in pilot.app.screen.note
            await pilot.click("#submit", offset=(2, 0))
            await pilot.pause()

    asyncio.run(flow())
    assert numbers() == []
