"""SQL editor for the current login, including explicit transactions and result exports."""

import asyncio
from pathlib import Path

import polars as pl
import psycopg
from psycopg.pq import TransactionStatus
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.widgets import Button, DataTable, Static, TextArea

from tdm.results import save_table, to_table
from tdm.services.session import ISOLATION_LEVELS, Problem, Session
from tdm.ui.common import Pane, button, cell
from tdm.ui.dialogs import Field, Form

PAGE_SIZE = 200
EXAMPLE = "SELECT patient_id, sex\nFROM public.patient\nORDER BY patient_id;"


def query(session: Session, text: str) -> tuple[str, pl.DataFrame | None]:
    """Keep the last table of a script and report all statement statuses."""
    command = text.strip().rstrip(";").strip().lower()
    controls = {"begin": session.begin, "start transaction": session.begin,
                "commit": session.commit, "rollback": session.rollback}
    if command in controls:
        return controls[command](), None
    cursor = session.editor_sql(text)
    results, table = [], None
    while True:
        if cursor.statusmessage:
            results.append(cursor.statusmessage)
        if cursor.description is not None:
            table = to_table(cursor)
        if not cursor.nextset():
            return " · ".join(results), table


class Console(Pane):
    result: pl.DataFrame | None = None
    offset = 0

    def compose(self) -> ComposeResult:
        with Horizontal(classes="toolbar"):
            yield Static("", id="mode", classes="grow")
            yield button("Options", "options")
            yield button("Load SQL", "load-sql")
            yield button("Run Ctrl+R", "run", "primary")
            yield button("Cancel", "stop", "danger")
        yield TextArea(EXAMPLE, language="sql", theme="vscode_dark", show_line_numbers=True,
                       tab_behavior="focus", soft_wrap=False, id="editor")
        with Horizontal(classes="toolbar"):
            yield button("Begin", "begin")
            yield button("Commit", "commit")
            yield button("Rollback", "rollback")
            yield button("Savepoint", "savepoint")
            yield button("Rollback to…", "rollback-to")
        yield DataTable(id="results", cursor_type="row")
        with Horizontal(classes="toolbar"):
            yield Static("", id="count", classes="grow muted")
            yield button("Previous", "previous")
            yield button("Next", "next")
            yield button("Export", "export")

    def load(self) -> None:
        self.controls()
        self.query_one(TextArea).focus()

    def controls(self, running: bool = False) -> None:
        session = self.workspace.session
        opened = session.in_transaction()
        failed = session.conn.info.transaction_status == TransactionStatus.INERROR
        state = "Failed" if failed else "Open" if opened else "Auto"
        mode = self.query_one("#mode", Static)
        mode.update(f"{state}  ·  {session.mode()}")
        mode.set_class(failed, "error")
        for control in self.query(Button):
            control.disabled = running
        self.query_one("#stop").display = running
        self.query_one("#stop").disabled = False
        self.query_one("#run").display = not running
        self.query_one("#previous").display = self.query_one("#next").display = (
            self.result is not None and self.result.height > PAGE_SIZE
        )
        if not running:
            self.query_one("#begin").disabled = self.query_one("#options").disabled = opened
            self.query_one("#commit").disabled = self.query_one("#savepoint").disabled = not opened or failed
            self.query_one("#rollback").disabled = self.query_one("#rollback-to").disabled = not opened
            self.query_one("#export").disabled = self.result is None
            self.query_one("#previous").disabled = self.offset == 0
            self.query_one("#next").disabled = self.result is None or self.offset + PAGE_SIZE >= self.result.height

    def display_page(self) -> None:
        grid = self.query_one(DataTable)
        grid.clear(columns=True)
        count = self.query_one("#count", Static)
        if self.result is None:
            count.update("")
            return
        total = self.result.height
        page = self.result.slice(self.offset, PAGE_SIZE)
        grid.add_columns(*(cell(name) for name in page.columns))
        grid.add_rows([cell(value) for value in row] for row in page.iter_rows())
        count.update(f"{self.offset+1}–{self.offset+page.height} of {total:,} rows" if total else "0 rows")

    def show_result(self, response: tuple[str, pl.DataFrame | None]) -> None:
        info, self.result = response
        self.display_page()
        self.workspace.status(info)

    def run_query(self, command: str | None = None) -> None:
        if self.workspace.busy:
            return
        text = command or self.query_one(TextArea).text
        if not text.strip():
            self.workspace.status("Enter a SQL statement first.", error=True)
            return
        self.result, self.offset = None, 0
        self.display_page()
        self.controls(running=True)
        session = self.workspace.session
        self.workspace.work_on(lambda: query(session, text), self.show_result, "Running…", finished=self.controls)

    def open_options(self) -> None:
        session = self.workspace.session

        def apply(values: dict) -> bool:
            session.set_defaults(values["isolation"], values["access"] == "read only")
            return True

        self.app.push_screen(Form("Transaction options", [
            Field("isolation", "Isolation", session.isolation, tuple(ISOLATION_LEVELS)),
            Field("access", "Access", "read only" if session.read_only else "read write", ("read write", "read only"))
        ], "Apply", apply, "Applies to new transactions in this session."), lambda _: self.controls())

    def point(self, restore: bool) -> None:
        session = self.workspace.session
        action = session.rollback if restore else session.savepoint
        title = "Roll back to savepoint" if restore else "Set savepoint"

        def done(result: str | None) -> None:
            self.controls()
            if result:
                self.workspace.status(result)

        self.app.push_screen(Form(title, [Field("point", "Savepoint name")], title,
                                  lambda v: action(v["point"])), done)

    def export(self) -> None:
        table = self.result
        if table is None:
            return

        def save(values: dict) -> str:
            path = Path(values["path"]).expanduser()
            if path.exists():
                raise Problem("That file already exists. Choose another name.")
            save_table(table, path)
            return f"Saved {table.height:,} rows to {path}."

        self.app.push_screen(Form("Export all rows", [Field("path", "CSV or Parquet path", "result.csv")],
                                  "Save", save), lambda result: self.workspace.status(result) if result else None)

    def load_sql(self) -> None:
        def loaded(text: str | None) -> None:
            if text is not None:
                editor = self.query_one(TextArea)
                editor.load_text(text)
                editor.focus()

        self.app.push_screen(Form("Load SQL file", [Field("path", "Local SQL path")], "Load",
                                  lambda v: Path(v["path"]).expanduser().read_text(),
                                  "Replaces the editor contents. Press Run to execute."), loaded)

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        name = event.button.id
        if name == "stop":
            event.button.disabled = True
            try:
                await asyncio.to_thread(self.workspace.session.conn.cancel)
            except psycopg.Error:
                self.workspace.status("Could not cancel. Check the connection.", error=True)
        elif self.workspace.busy:
            return
        elif name == "run":
            self.run_query()
        elif name in ("begin", "commit", "rollback"):
            self.run_query(name)
        elif name in ("savepoint", "rollback-to"):
            self.point(name == "rollback-to")
        elif name == "options":
            self.open_options()
        elif name == "load-sql":
            self.load_sql()
        elif name == "export":
            self.export()
        elif name in ("next", "previous"):
            self.offset += PAGE_SIZE if name == "next" else -PAGE_SIZE
            self.display_page()
            self.controls()
