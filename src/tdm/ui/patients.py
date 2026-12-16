"""Searchable patient list, recordings and seizure details."""

from pathlib import Path
from typing import TYPE_CHECKING

from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.widgets import Button, DataTable, Input, Label, Static

from tdm.services import overview, patients, recordings
from tdm.ui.common import Pane, Table, button
from tdm.ui.dialogs import Field, Form

if TYPE_CHECKING:
    from tdm.ui.app import Workspace


def register(workspace: "Workspace") -> None:
    if workspace.busy:
        return

    def added(patient_id: int | None) -> None:
        if patient_id:
            workspace.patient_id = patient_id
            workspace.query_one("#search", Input).value = ""
            workspace.action_tab("details")

    fields = [Field("sex", "Sex", "U", ("F", "M", "U")), Field("name", "Name"),
              Field("address", "Address (optional)", optional=True),
              Field("birth_date", "Date of birth · YYYY-MM-DD (optional)", optional=True),
              Field("hospital_no", "Hospital number (optional)", optional=True)]
    workspace.app.push_screen(Form("Add patient", fields, "Add patient",
                                   lambda values: patients.register(workspace.session, lambda: values)), added)


class Patients(Pane):
    def compose(self) -> ComposeResult:
        with Horizontal(classes="toolbar"):
            yield Label("Patients", classes="title grow")
            yield Input(placeholder="Search ID", id="search", compact=True)
            if self.workspace.has("admin", "medical_user"):
                yield button("+ Add patient", "add-patient", "primary")
        yield Table("people", "Patient", "Sex", "Recordings", "Seizures", "EEG hours")
        with Horizontal(classes="toolbar"):
            yield Static("", id="matches", classes="grow muted")
            yield button("Open patient", "open-patient")

    def load(self) -> None:
        self.workspace.work_on(lambda: overview.patients(self.workspace.session), self.loaded)

    def loaded(self, rows: list[overview.Patient]) -> None:
        self.rows = rows
        self.filter_rows()
        self.query_one(Table).focus()

    @on(Input.Changed, "#search")
    def filter_rows(self) -> None:
        term = self.query_one(Input).value.strip().lstrip("#")
        self.matches = [row for row in getattr(self, "rows", []) if term in f"{row.id:03}"]
        selected = next((i for i, row in enumerate(self.matches) if row.id == self.workspace.patient_id), 0)
        self.query_one(Table).fill([(f"#{p.id:03}", p.sex, p.recordings, p.seizures, f"{p.seconds/3600:.2f}")
                                    for p in self.matches], selected)
        self.query_one("#matches", Static).update("1 patient" if len(self.matches) == 1 else
                                                  f"{len(self.matches)} patients" if self.matches else "No patients found.")
        self.query_one("#open-patient").disabled = not self.matches

    @on(Button.Pressed, "#add-patient")
    def add(self) -> None:
        register(self.workspace)

    @on(Button.Pressed, "#open-patient")
    @on(Input.Submitted, "#search")
    @on(DataTable.RowSelected, "#people")
    def open_patient(self) -> None:
        if not self.workspace.busy and getattr(self, "matches", []):
            self.workspace.patient_id = self.matches[self.query_one(Table).cursor_row].id
            self.workspace.action_tab("details")


class Details(Pane):
    def compose(self) -> ComposeResult:
        medical = self.workspace.has("admin", "medical_user")
        with Horizontal(classes="toolbar"):
            yield button("← Patients", "back")
            yield Label("", id="patient-title", classes="title grow")
            if medical:
                yield button("Personal details", "identity")
                yield button("+ Add EDF", "add-edf", "primary")
        yield Table("files", "Recording", "Age", "Duration", "Rate", "Channels", "Seizures")
        with Horizontal(classes="toolbar"):
            yield Label("Seizure annotations", classes="title grow")
            if medical:
                yield button("Remove EDF", "remove-edf", "warning")
        yield Table("annotations", "Recording", "Start (s)", "End (s)", "Duration (s)", selectable=False)
        with Horizontal(classes="toolbar"):
            yield Static("", id="npy-name", classes="grow muted")
            if self.workspace.has("admin", "developer"):
                yield button("Upload NPY", "upload-npy")
                yield button("Remove NPY", "remove-npy", "warning")

    def load(self) -> None:
        pid = self.workspace.patient_id
        if pid is None:
            return
        self.pid = pid
        self.records: list[overview.Recording] = []
        self.query_one("#patient-title", Label).update(f"  Patient #{pid:03}")
        self.query_one("#npy-name", Static).update(f"NPY target  ·  patient_{pid}.npy")
        for table in self.query(Table):
            table.clear()
        self.workspace.work_on(lambda: overview.details(self.workspace.session, pid), self.loaded)

    def loaded(self, data: tuple[list[overview.Recording], list[tuple]]) -> None:
        self.records, intervals = data
        files = self.query_one("#files", Table)
        files.fill([(f"#{r.id:03}", r.age, f"{r.seconds:.2f} s", f"{r.hz} Hz", r.channels, r.seizures)
                    for r in self.records] or [("None yet", "", "", "", "", "")])
        self.query_one("#annotations", Table).fill([(f"#{rid:03}", start, end, end-start)
                                                   for rid, start, end in intervals] or [("None", "", "", "")])
        for control in self.query("#remove-edf"):
            control.disabled = not self.records
        files.focus()

    @on(DataTable.RowHighlighted, "#files")
    def selected_file(self) -> None:
        index = self.query_one("#files", Table).cursor_row
        for control in self.query("#remove-edf").results(Button):
            control.label = f"Remove EDF #{self.records[index].id:03}" if index < len(self.records) else "Remove EDF"

    def updated(self, result: str | None) -> None:
        if result:
            self.load()
            self.app.notify(result, markup=False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if self.workspace.busy:
            return
        session, pid = self.workspace.session, self.pid
        name = event.button.id
        if name == "back":
            self.workspace.action_tab("patients")
        elif name == "identity":
            self.workspace.work_on(lambda: patients.identity(session, pid), self.show_identity)
        elif name == "add-edf":
            self.app.push_screen(Form(f"Add recording to #{pid:03}", [
                Field("path", "Local EDF path"), Field("age", "Age at recording (years)")], "Add recording",
                lambda v: recordings.add(session, pid, Path(v["path"]).expanduser(), lambda: v["age"]),
                "The summary next to the EDF supplies seizure times."), self.updated)
        elif name == "remove-edf" and self.records:
            rid = self.records[self.query_one("#files", Table).cursor_row].id
            self.app.push_screen(Form(f"Remove recording #{rid:03}?", [], "Remove",
                                      lambda _: recordings.remove(session, rid),
                                      f"Remove its signal and annotations from patient #{pid:03}.", danger=True), self.updated)
        elif name == "upload-npy":
            self.app.push_screen(Form(f"Upload patient_{pid}.npy", [Field("path", "Local NPY path")], "Upload",
                                      lambda v: recordings.upload_npy(session, pid, Path(v["path"]).expanduser()),
                                      "This replaces any existing processed file on Hugging Face."), self.updated)
        elif name == "remove-npy":
            self.app.push_screen(Form(f"Remove patient_{pid}.npy?", [], "Remove",
                                      lambda _: recordings.remove_npy(session, pid),
                                      "Delete the processed file from Hugging Face.", danger=True), self.updated)

    def show_identity(self, values: tuple) -> None:
        labels = ("Name", "Address", "Birth date", "Hospital no.")
        body = "\n".join(f"{name:<14}{value or '—'}" for name, value in zip(labels, values, strict=True))
        self.app.push_screen(Form(f"Patient #{self.pid:03} · Personal details", [], "Close", None, body))
