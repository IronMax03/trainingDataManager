"""Full-screen terminal client. One PostgreSQL session per login, one operation at a time."""

import asyncio
from collections.abc import Callable
from typing import Any, ClassVar

import psycopg
from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Button, ContentSwitcher, Input, Label, Static, TextArea

from tdm.db import LoginError, login, project_role, server_address
from tdm.services.session import Session
from tdm.ui.common import Pane, button
from tdm.ui.dashboard import Dashboard
from tdm.ui.dialogs import Form, message
from tdm.ui.patients import Details, Patients
from tdm.ui.sql_console import Console
from tdm.ui.users import Users

TABS = {"dashboard": "Dashboard", "patients": "Patients", "sql": "SQL Console", "users": "Users"}


class TrainingDataApp(App):
    CSS_PATH = "styles.tcss"
    TITLE = "Training Data Manager"
    ENABLE_COMMAND_PALETTE = False
    connecting = False
    session: Session | None = None

    def compose(self) -> ComposeResult:
        with Vertical(id="login"):
            yield Label(" TDM ", classes="logo")
            yield Label("Training Data Manager", classes="title")
            yield Label("PostgreSQL username", classes="field-label")
            yield Input(id="username", compact=True)
            yield Label("Password", classes="field-label")
            yield Input(id="password", password=True, compact=True)
            yield Static("", id="login-error", markup=False)
            with Horizontal(classes="actions"):
                yield button("Quit", "quit-login")
                yield button("Sign in", "sign-in", "primary")

    @on(Input.Submitted, "#username")
    def focus_password(self) -> None:
        self.query_one("#password").focus()

    @on(Button.Pressed, "#quit-login")
    def close_login(self) -> None:
        self.exit()

    @on(Button.Pressed, "#sign-in")
    @on(Input.Submitted, "#password")
    async def connect(self) -> None:
        if self.connecting or self.session:
            return
        user = self.query_one("#username", Input).value.strip()
        password = self.query_one("#password", Input)
        info = self.query_one("#login-error", Static)
        if not user or not password.value:
            info.update("Enter your PostgreSQL username and password.")
            return
        self.connecting = True
        info.update("Connecting…")
        self.query_one("#login").disabled = True
        secret, password.value = password.value, ""
        try:
            conn = await asyncio.to_thread(login, server_address(), user, secret)
            try:
                role = await asyncio.to_thread(project_role, conn)
            except Exception:
                conn.close()
                raise
        except LoginError as error:
            info.update(str(error))
        except (ValueError, psycopg.Error):
            info.update("Could not start a session. Check the database settings.")
        else:
            self.session = Session(conn)
            info.update("")
            self.push_screen(Workspace(self.session, user, role))
        finally:
            self.connecting = False
            self.screen_stack[0].query_one("#login").disabled = False
            if not self.session:
                password.focus()

    async def action_quit(self) -> None:
        if isinstance(self.screen, Workspace):
            self.screen.request_exit()
        elif isinstance(self.screen, Form):
            self.screen.action_cancel()
        elif not self.connecting:
            self.exit()

    def on_unmount(self) -> None:
        if self.session:
            self.session.conn.close()  # closes without committing an unfinished transaction


class Workspace(Screen):
    BINDINGS: ClassVar[list[BindingType]] = [
        *(Binding(f"f{i}", f"tab('{tab}')", title) for i, (tab, title) in enumerate(TABS.items(), 1)),
        Binding("f5", "reload", "Refresh"),
        Binding("ctrl+r", "run_sql", "Run query", priority=True),
        ("escape", "back", "Back"),
    ]

    def __init__(self, session: Session, user: str, role: str) -> None:
        super().__init__()
        self.session, self.username, self.role = session, user, role
        self.busy = False
        self.patient_id: int | None = None

    def has(self, *roles: str) -> bool:
        return bool(set(self.role.split(", ")).intersection(roles))

    def compose(self) -> ComposeResult:
        with Horizontal(id="top"):
            yield Label(" TDM ", classes="logo")
            yield Static("Training Data Manager", id="brand")
            yield Label(f"{self.username}  ·  {self.role}", id="account", markup=False)
        with Horizontal(id="tabs"):
            for i, (tab, title) in enumerate(TABS.items(), 1):
                yield button(f"{i} {title}", "tab-" + tab, "tab")
        with ContentSwitcher(initial="dashboard", id="panes"):
            yield Dashboard(id="dashboard")
            yield Patients(id="patients")
            yield Details(id="details")
            yield Console(id="sql")
            yield Users(id="users")
        yield Static("", id="status", markup=False)
        with Horizontal(id="footer"):
            yield Static("Tab  Focus    ↑ ↓  Select    Enter  Open", id="hint")
            yield button("F5 Refresh", "refresh")
            yield button("Q Quit", "quit")

    def on_mount(self) -> None:
        self.action_tab("dashboard")

    @property
    def current(self) -> str:
        return self.query_one("#panes", ContentSwitcher).current or "dashboard"

    def status(self, text: str = "", *, error: bool = False) -> None:
        status = self.query_one("#status", Static)
        status.set_class(error, "error")
        status.update(text)

    def work_on(self, work: Callable[[], Any], done: Callable, label: str = "Loading…",
                *, finished: Callable | None = None) -> None:
        """Run blocking database and disk work off the UI thread. Don't interleave session commands."""
        if self.busy:
            return
        self.busy = True
        self.status(label)

        async def perform() -> None:
            try:
                result = await asyncio.to_thread(work)
            except psycopg.errors.UndefinedTable:
                self.status("Dataset tables missing. Follow the database setup steps in the README.", error=True)
            except Exception as error:  # noqa: BLE001 - show database, disk and network failures in the UI
                self.status(message(error), error=True)
            else:
                self.status()
                done(result)
            finally:
                self.busy = False
                if finished:
                    finished()

        self.run_worker(perform())

    def action_tab(self, tab: str) -> None:
        if self.busy:
            return
        if self.session.in_transaction() and tab != "sql":
            self.status("Commit or roll back in SQL Console before changing tabs.", error=True)
            return
        self.query_one("#panes", ContentSwitcher).current = tab
        self.query_one("#refresh").display = tab != "sql"
        self.query_one("#hint", Static).update("Ctrl+R  Run SQL    Esc  Leave editor" if tab == "sql" else
                                               "Tab  Focus    ↑ ↓  Select    Enter  Open")
        self.status()
        for key in TABS:
            self.query_one("#tab-" + key).set_class(key == ("patients" if tab == "details" else tab), "active")
        self.query_one("#" + tab, Pane).load()

    def action_reload(self) -> None:
        if self.current != "sql":
            self.action_tab(self.current)

    def action_back(self) -> None:
        if self.current == "details":
            self.action_tab("patients")
        else:
            self.query_one(".active").focus()

    def action_run_sql(self) -> None:
        if self.current == "sql" and not self.busy:
            self.query_one(Console).run_query()

    def on_key(self, event) -> None:
        if isinstance(self.focused, (Input, TextArea)):
            return
        if event.key in ("1", "2", "3", "4"):
            self.action_tab(list(TABS)[int(event.key) - 1])
        elif event.key == "q":
            self.request_exit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        name = event.button.id or ""
        if name.startswith("tab-"):
            self.action_tab(name[4:])
        elif name == "refresh":
            self.action_reload()
        elif name == "quit":
            self.request_exit()

    def request_exit(self) -> None:
        if self.busy:
            self.status("Wait for the operation to finish before quitting.")
        elif self.session.in_transaction():
            self.app.push_screen(Form("Roll back and quit?", [], "Roll back and quit", lambda _: True,
                                      "Uncommitted changes will be lost.", danger=True),
                                 lambda confirmed: self.app.exit() if confirmed else None)
        else:
            self.app.exit()
