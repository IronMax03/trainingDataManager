"""Shared controls for the four tabs and patient detail view."""

from typing import TYPE_CHECKING, cast

from rich.text import Text
from textual.containers import VerticalScroll
from textual.widgets import Button, DataTable

from tdm.services.overview import Recording

if TYPE_CHECKING:
    from tdm.ui.app import Workspace


def button(label: str, name: str, style: str = "") -> Button:
    return Button(label, id=name, classes=style, compact=True)


def cell(value: object) -> Text:
    # Database values are literal text, never Textual markup.
    return Text("—" if value is None else str(value).replace("\n", " ").replace("\r", " "))


class Table(DataTable):
    """Evenly spaced columns for small tables, with horizontal scrolling on narrow terminals."""

    def __init__(self, name: str, *labels: str, selectable: bool = True) -> None:
        super().__init__(id=name, cursor_type="row", show_cursor=selectable)
        self.labels = labels

    def fill(self, rows: list[tuple], select: int = 0) -> None:
        self.clear(columns=True)
        width = max(60, self.app.size.width - 6)
        widths = [max([len(label)] + [len(str(row[i])) for row in rows]) + 2
                  for i, label in enumerate(self.labels)]
        extra = max(0, width - sum(widths))
        grow, left = divmod(extra, len(widths))
        for i, label in enumerate(self.labels):
            self.add_column(label, width=widths[i] + grow + int(i < left) - 2)
        for row in rows:
            self.add_row(*(cell(value) for value in row))
        if rows:
            self.move_cursor(row=min(select, len(rows) - 1), animate=False)


def recording_row(record: Recording) -> tuple:
    return (f"#{record.id:03}", f"#{record.patient:03}", f"{float(record.seconds) / 60:.2f} min",
            f"{record.hz} Hz", record.channels, record.seizures)


class Pane(VerticalScroll):
    @property
    def workspace(self) -> "Workspace":
        return cast("Workspace", self.screen)

    def load(self) -> None:
        """Reload on tab selection and refresh."""
