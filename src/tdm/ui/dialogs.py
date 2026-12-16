"""Forms, confirmations and read-only popups. Keep invalid forms open for correction."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, ClassVar

import psycopg
from textual import on
from textual.app import ComposeResult
from textual.binding import BindingType
from textual.containers import Horizontal, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Select, Static

from tdm.services.session import Problem, first_line
from tdm.ui.common import button


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    initial: str = ""
    choices: tuple[str, ...] = ()
    optional: bool = False
    secret: bool = False


def message(error: Exception) -> str:
    if isinstance(error, Problem):
        return str(error)
    if isinstance(error, psycopg.Error):
        return error.diag.message_primary or "Database request failed. Check your connection."
    return first_line(error)


class Form(ModalScreen):
    BINDINGS: ClassVar[list[BindingType]] = [("escape", "cancel", "Cancel")]

    def __init__(self, heading: str, fields: list[Field], submit: str,
                 save: Callable[[dict[str, str]], Any] | None, note: str = "", *, danger: bool = False):
        super().__init__()
        self.heading, self.fields, self.submit = heading, fields, submit
        self.save, self.note, self.danger = save, note, danger
        self.pending = False

    def compose(self) -> ComposeResult:
        with VerticalScroll(classes="dialog"):
            yield Label(self.heading, classes="title", markup=False)
            if self.note:
                yield Static(self.note, classes="note", markup=False)
            for field in self.fields:
                yield Label(field.label, classes="field-label")
                if field.choices:
                    yield Select([(v, v) for v in field.choices], value=field.initial,
                                 allow_blank=False, compact=True, id=field.key)
                else:
                    yield Input(field.initial, password=field.secret, id=field.key, compact=True)
            yield Static("", id="validation", markup=False)
            with Horizontal(classes="actions"):
                if self.save is not None:
                    yield button("Cancel", "cancel")
                yield button(self.submit, "submit", "danger" if self.danger else "primary")

    def on_mount(self) -> None:
        if self.fields:
            self.query_one("#" + self.fields[0].key).focus()
        else:
            self.query_one("#cancel" if self.save else "#submit").focus()

    def action_cancel(self) -> None:
        if not self.pending:
            self.dismiss(None)

    @on(Input.Submitted)
    def advance(self, event: Input.Submitted) -> None:
        if event.input.id == self.fields[-1].key:
            self.query_one("#submit", Button).press()
        else:
            self.focus_next()

    @on(Button.Pressed)
    async def respond(self, event: Button.Pressed) -> None:
        event.stop()
        if self.pending:
            return
        if event.button.id == "cancel" or self.save is None:
            self.dismiss(None)
            return
        validation = self.query_one("#validation", Static)
        values = {}
        for field in self.fields:
            widget = self.query_one(f"#{field.key}")
            if isinstance(widget, Select):
                value = str(widget.value)
            else:
                value = self.query_one(f"#{field.key}", Input).value
            if not field.secret:
                value = value.strip()
            if not value and not field.optional:
                validation.update(f"Enter {field.label.lower()}.")
                widget.focus()
                return
            values[field.key] = value
        self.pending = True
        self.query_one(".actions").disabled = True
        validation.update("Working…")
        try:
            result = await asyncio.to_thread(self.save, values)
        except Exception as error:  # noqa: BLE001 - keep the form open on any operation failure
            validation.update(message(error))
            self.query_one(".actions").disabled = False
            self.pending = False
            return
        self.dismiss(result)
