from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.widgets import Button, DataTable, Label

from tdm.db import PROJECT_ROLES
from tdm.services import users
from tdm.ui.common import Pane, Table, button
from tdm.ui.dialogs import Field, Form


class Users(Pane):
    def compose(self) -> ComposeResult:
        with Horizontal(classes="toolbar"):
            yield Label("Users", classes="title grow")
            if self.workspace.has("admin"):
                yield button("+ Add user", "add-user", "primary")
        yield Table("accounts", "Username", "Role")
        if self.workspace.has("admin"):
            with Horizontal(classes="toolbar"):
                yield button("Change role", "change-role", "manage")
                yield button("Remove user", "remove-user", "manage warning")

    def load(self) -> None:
        self.workspace.work_on(lambda: users.listing(self.workspace.session).fetchall(), self.loaded)

    def loaded(self, rows: list[tuple]) -> None:
        self.rows = rows
        table = self.query_one(Table)
        table.fill(rows or [("No users", "")])
        table.focus()
        self.selection()

    @on(DataTable.RowHighlighted)
    def selection(self) -> None:
        row = self.query_one(Table).cursor_row
        for control in self.query(".manage"):
            control.disabled = not self.rows or self.rows[row][0] == self.workspace.username

    def updated(self, result: str | None) -> None:
        if result:
            self.load()
            self.app.notify(result, markup=False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if self.workspace.busy or not self.workspace.has("admin"):
            return
        session = self.workspace.session
        roles = tuple(PROJECT_ROLES)
        if event.button.id == "add-user":
            self.app.push_screen(Form("Add user", [
                Field("user", "Username"), Field("role", "Role", "developer", roles),
                Field("new-password", "Password", secret=True), Field("repeat", "Repeat password", secret=True)
            ], "Create user", lambda v: users.create(session, v["user"], v["role"], v["new-password"], v["repeat"])),
                self.updated)
        elif getattr(self, "rows", []):
            name, group = self.rows[self.query_one(Table).cursor_row]
            if event.button.id == "remove-user":
                self.app.push_screen(Form(f"Remove {name}?", [], "Remove", lambda _: users.remove(session, name),
                                          "This account will lose access.", danger=True), self.updated)
            elif event.button.id == "change-role":
                self.app.push_screen(Form(f"Change role for {name}", [Field("role", "Role", group, roles)],
                                          "Change role", lambda v: users.set_group(session, name, v["role"])), self.updated)
