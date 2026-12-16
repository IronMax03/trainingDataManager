"""Dataset summary, recent recordings and role-aware download."""

from pathlib import Path

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.widgets import Button, DataTable, Label, Static

from tdm.services import downloads, overview
from tdm.services.session import Problem
from tdm.ui.common import Pane, Table, button, recording_row
from tdm.ui.dialogs import Field, Form
from tdm.ui.patients import register


class Dashboard(Pane):
    def compose(self) -> ComposeResult:
        with Horizontal(classes="toolbar"):
            yield Label("Dataset overview", classes="title grow")
            if self.workspace.has("admin", "medical_user"):
                yield button("+ Add patient", "quick-add")
            yield button("Download dataset", "download", "primary")
        with Horizontal(id="metrics"):
            for key in ("Patients", "Recordings", "Seizures", "EEG hours"):
                yield Static(key, classes="metric")
        yield Static(id="composition")
        yield Static(id="ratio")
        with Horizontal(classes="toolbar"):
            yield Label("Recent recordings", classes="title grow")
            yield button("Open patient", "open-recent")
        yield Table("recent", "ID", "Patient", "Duration", "Rate", "Channels", "Seizures")
        yield Static("", id="empty-recent", classes="muted")

    def load(self) -> None:
        self.query_one("#open-recent").disabled = True
        self.workspace.work_on(lambda: overview.dashboard(self.workspace.session), self.render_summary)

    def render_summary(self, data: overview.Dashboard) -> None:
        self.recent = data.recent
        for widget, name, value in zip(self.query(".metric"), ("Patients", "Recordings", "Seizures", "EEG hours"),
                                       (data.patients, data.recordings, data.seizures, f"{data.hours:.2f}"), strict=True):
            if isinstance(widget, Static):
                widget.update(f"[#a8bdd1]{name}[/]\n[bold]{value}[/]")
        self.total, self.positive = data.windows, data.positive
        self.draw_ratio()
        self.query_one("#open-recent").disabled = not self.recent
        table = self.query_one("#recent", Table)
        table.fill([recording_row(row) for row in self.recent])
        self.query_one("#empty-recent", Static).update("" if self.recent else "No recordings yet.")
        table.focus()

    def on_resize(self) -> None:
        if hasattr(self, "total"):
            self.draw_ratio()

    def draw_ratio(self) -> None:
        fraction = self.positive / self.total if self.total else 0
        length = max(10, self.app.size.width - 4)
        marked = max(int(fraction > 0), round(length * fraction))
        bar = Text("━" * (length - marked), style="#428995" if self.total else "#334354")
        bar.append("━" * marked, style="#ffc782")
        self.query_one("#ratio", Static).update(bar)
        summary = (f"[bold]{self.total:,} one-second windows[/]   [#80cfdb]No seizure {1-fraction:.2%}[/]"
                   f"   [#ffc782]Seizure {fraction:.2%}[/]") if self.total else "No full one-second windows yet."
        self.query_one("#composition", Static).update(summary)

    @on(Button.Pressed, "#quick-add")
    def add(self) -> None:
        register(self.workspace)

    @on(Button.Pressed, "#open-recent")
    @on(DataTable.RowSelected, "#recent")
    def open_patient(self) -> None:
        if not self.workspace.busy and getattr(self, "recent", []):
            self.workspace.patient_id = self.recent[self.query_one("#recent", Table).cursor_row].patient
            self.workspace.action_tab("details")

    @on(Button.Pressed, "#download")
    def download(self) -> None:
        session = self.workspace.session
        self.workspace.work_on(lambda: downloads.includes_identity(session), self.download_form)

    def download_form(self, private: bool) -> None:
        session = self.workspace.session

        def save(values: dict) -> str:
            folder = Path(values["folder"]).expanduser()
            if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
                raise Problem("Choose a new or empty folder to keep downloads separate.")
            return downloads.download(session, folder, expected_private=private)

        note = ("Includes decrypted personal data. Keep this folder private and local." if private else
                "Clinical data and signals only. Personal fields are excluded.")
        self.app.push_screen(Form("Download dataset", [Field("folder", "Local folder", "downloads")],
                                  "Download", save, note),
                             lambda result: self.workspace.status(result) if result else None)
