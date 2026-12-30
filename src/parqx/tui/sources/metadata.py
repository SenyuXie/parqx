"""Read-only Parquet metadata for a ready source tab."""

import asyncio
from collections.abc import Callable
from concurrent.futures import Executor
from typing import ClassVar

import pyarrow as pa
from rich.cells import cell_len, split_text
from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import ContentSwitcher, Input, Static
from textual.worker import Worker

from parqx.data.key_value import KeyValue
from parqx.data.parquet import ParquetSource
from parqx.data.row_groups import ColumnChunk, RowGroup
from parqx.data.schema import SchemaNode
from parqx.metadata_report import (
    COLUMN_HEADINGS,
    ENTRY_HEADINGS,
    GROUP_HEADINGS,
    NO_ENTRIES,
    SCHEMA_HEADINGS,
    column_row,
    entry_row,
    group_row,
    overview_table,
    schema_row,
)
from parqx.tui.cell_formatter import escape_controls
from parqx.tui.sources.metadata_list import MetadataList
from parqx.tui.values.reader import ScalarReader


def _field_details(field: SchemaNode) -> str:
    path = " → ".join(escape_controls(name) for name in field.path)
    _, physical, logical, repetition = schema_row(field)
    return (
        f"Path\n{path}\n\nPhysical    {physical}\n"
        f"Logical     {logical}\nRepetition  {repetition}"
    )


def _entry_details(entry: KeyValue) -> str:
    key, value = entry_row(entry, preview=False)
    return f"Key\n{key}\n\nValue\n{value}"


def _column_details(column: ColumnChunk) -> str:
    path, minimum, maximum, nulls = column_row(column, preview=False)
    logical = escape_controls(column.logical_type or "—")
    return (
        f"Path\n{path}\n\nPhysical    {column.physical_type}\nLogical     {logical}\n"
        f"Codec       {column.compression}\nMin         {minimum}\n"
        f"Max         {maximum}\nNull Count  {nulls}"
    )


class _MetadataTitle(Static):
    """Keep the SQL name's disambiguating suffix visible on narrow screens."""

    def __init__(self, source_title: str) -> None:
        super().__init__(id="metadata-title")
        self._title = f"Metadata · {escape_controls(source_title)}"
        self.tooltip = Text(self._title)

    def render(self) -> Text:
        width = self.size.width
        length = cell_len(self._title)
        if not width or length <= width:
            return Text(self._title)
        tail = width // 2
        prefix, _ = split_text(self._title, width - tail - 1)
        _, suffix = split_text(self._title, length - tail)
        return Text(f"{prefix}…{suffix}")


class MetadataDetails(ScalarReader):
    """Index detail lines in cancellable batches using the value reader."""

    def on_resize(self) -> None:
        """Keep text inside the viewport even when a scrollbar appears."""
        if self.size.width:
            self.reflow(max(1, self.size.width - self.styles.scrollbar_size_vertical))


class MetadataDialog(ModalScreen[None]):
    """Keep the underlying table and its value browser mounted and untouched."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "escape", show=False, priority=True),
        Binding("slash", "filter", show=False),
        Binding("up", "filter_move(-1)", show=False),
        Binding("down", "filter_move(1)", show=False),
        Binding("left", "section(-1)", show=False, priority=True),
        Binding("right", "section(1)", show=False, priority=True),
        Binding("enter", "details", show=False),
        Binding("backspace", "back", show=False),
    ]

    DEFAULT_CSS = """
    MetadataDialog {
        align: center middle;
        & > #metadata-dialog {
            width: 94;
            max-width: 95%;
            height: 20;
            max-height: 90%;
            padding: 1 2;
            border: round $primary;
            background: $surface;
        }
        #metadata-title {
            color: $accent;
            text-style: bold;
            height: 1;
        }
        #sections { margin: 1 0; }
        #group-summary { color: $accent; }
        ContentSwitcher { height: 1fr; }
        #hints { margin-top: 1; color: $text-muted; }
    }
    """

    def __init__(
        self, source_title: str, source: ParquetSource, executor: Executor | None
    ) -> None:
        """Capture the initiating source and its worker pool."""
        super().__init__()
        self._title = _MetadataTitle(source_title)
        self._source = source
        self._executor = executor
        self._body = Static("Loading metadata…", id="overview", markup=False)
        self._summary = VerticalScroll(self._body, id="summary")
        self._schema = MetadataList[SchemaNode](
            "schema",
            SCHEMA_HEADINGS,
            (35, 22, 25, 18),
            schema_row,
            format_details=_field_details,
            search_path=lambda field: field.path,
        )
        self._groups = MetadataList[RowGroup](
            "row-groups", GROUP_HEADINGS, (10, 19, 49, 22), group_row
        )
        self._group: RowGroup | None = None
        self._group_summary = Static(id="group-summary", markup=False)
        self._group_summary.display = False
        self._columns = MetadataList[ColumnChunk](
            "column-statistics",
            COLUMN_HEADINGS,
            (38, 22, 22, 18),
            column_row,
            format_details=_column_details,
            search_path=lambda column: (column.path[-1],),
        )
        self._entries = MetadataList[KeyValue](
            "key-value",
            ENTRY_HEADINGS,
            (1, 2),
            entry_row,
            format_details=_entry_details,
            search_path=lambda entry: (
                entry.key
                if isinstance(entry.key, str)
                else f"binary 0x{entry.key.hex()}",
            ),
            empty_message=NO_ENTRIES,
        )
        self._sections = (
            ("Overview", self._summary),
            ("Schema", self._schema),
            ("Row Groups", self._groups),
            ("Key-Value", self._entries),
        )
        self._index = 0
        self._tabs = Static(id="sections")
        self._search = Input(
            placeholder="Filter fields", compact=True, select_on_focus=False
        )
        self._search.display = False
        self._hints = Static("Esc Close", id="hints")
        self._detail_status = Static(id="detail-status", markup=False)
        self._detail_worker: Worker[None] | None = None
        self._reader = MetadataDetails(classes="metadata-details")
        self._reader.id = "reader"
        self._switcher = ContentSwitcher(
            *(view for _, view in self._sections),
            self._columns,
            self._detail_status,
            self._reader,
            initial="summary",
        )
        self._ready = False

    def compose(self) -> ComposeResult:
        """Keep the file name and navigation outside the scrolling body."""
        with Vertical(id="metadata-dialog"):
            yield self._title
            yield self._tabs
            yield self._group_summary
            yield self._search
            yield self._switcher
            yield self._hints

    @work(description="Inspect Parquet metadata")
    async def on_mount(self) -> None:
        """Load only on request and keep any read failure inside this dialog."""
        try:
            metadata = await asyncio.get_running_loop().run_in_executor(
                self._executor, self._source.read_metadata
            )
        except Exception as exc:
            reason = str(exc) or type(exc).__name__
            self._body.update(f"Read error: {escape_controls(reason)}")
        else:
            table = overview_table(metadata)
            table.title = None
            table.expand = True
            self._body.update(table)
            self._schema.load(metadata.schema)
            self._groups.load(metadata.row_groups)
            self._entries.load(metadata.key_value_metadata)
            self._ready = True
            self.action_section(0)

    def action_section(self, delta: int) -> None:
        """Switch views without unmounting the previous list or moving its cursor."""
        if not self._ready:
            return
        self._index = (self._index + delta) % len(self._sections)
        _, section = self._sections[self._index]
        tabs = Text()
        for index, (title, _) in enumerate(self._sections):
            tabs.append(f" {title} ", "bold reverse" if index == self._index else "dim")
            tabs.append("  ")
        self._tabs.update(tabs)
        view = (
            self._columns
            if section is self._groups and self._group is not None
            else section
        )
        self._group_summary.display = view is self._columns
        self._clear_details()
        self._switcher.current = view.id
        if isinstance(view, MetadataList) and view.filtering:
            self._show_filter(view.filter_text)
            return
        self._search.display = False
        hints = "← → Sections  ↑ ↓ Move"
        if isinstance(view, MetadataList) and view.searchable:
            hints += "  / Filter"
        if isinstance(view, MetadataList) and view.selected is not None:
            hints += "  Enter Columns" if view is self._groups else "  Enter Details"
        if view is self._columns:
            hints += "  ⌫ Back"
        self._hints.update(hints + "  Esc Close")
        view.focus(scroll_visible=False)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Leave horizontal arrows and editing keys with the focused input."""
        if self._search.has_focus and action in {"section", "back", "filter"}:
            return False
        return super().check_action(action, parameters)

    def action_filter(self) -> None:
        """Start live filtering in a searchable list."""
        view = self._switcher.visible_content
        if isinstance(view, MetadataList) and view.searchable:
            view.start_filter()
            self._show_filter(view.filter_text)

    def _show_filter(self, text: str) -> None:
        self._search.placeholder = (
            "Filter keys"
            if self._switcher.visible_content is self._entries
            else "Filter fields"
        )
        with self._search.prevent(Input.Changed):
            self._search.value = text
        self._search.display = True
        self._search.focus(scroll_visible=False)
        self._hints.update("↑ ↓ Select    Enter Details    Esc Clear filter")

    @on(Input.Changed)
    def _filter_changed(self, event: Input.Changed) -> None:
        view = self._switcher.visible_content
        if isinstance(view, MetadataList):
            view.filter_rows(event.value)

    def action_filter_move(self, delta: int) -> None:
        """Navigate matches without leaving the filter."""
        view = self._switcher.visible_content
        if isinstance(view, MetadataList) and self._search.has_focus:
            view.action_move(delta)

    def action_escape(self) -> None:
        """Clear a focused filter or close Metadata from any depth."""
        view = self._switcher.visible_content
        if self._search.has_focus and isinstance(view, MetadataList):
            view.clear_filter()
            self.action_section(0)
        else:
            self._clear_details()
            self.dismiss()

    def _clear_details(self) -> None:
        # Cancelling the waiter discards even a result already in flight.
        if self._detail_worker is not None:
            self._detail_worker.cancel()
            self._detail_worker = None
        self._reader.clear()

    @on(Input.Submitted)
    def action_details(self) -> None:
        """Format only the item the user has opened."""
        view = self._switcher.visible_content
        if view is self._groups and (group := self._groups.selected) is not None:
            self._group = group
            number, rows, size, codec = group_row(group)
            self._group_summary.update(
                f"Column Statistics · Group {number} · {rows} rows · {size} · {codec}"
            )
            self._columns.load(group.columns)
            self.action_section(0)
            return
        if (
            not isinstance(view, MetadataList)
            or (format_item := view.detail_formatter()) is None
        ):
            return
        self._search.display = False
        self.set_focus(None)
        self._detail_status.update("Loading details…")
        self._switcher.current = self._detail_status.id
        self._hints.update("← → Sections    Backspace Back    Esc Close")
        self._detail_worker = self._load_details(format_item)

    @work(description="Format metadata details")
    async def _load_details(self, format_item: Callable[[], str]) -> None:
        try:
            value = await asyncio.get_running_loop().run_in_executor(
                self._executor, lambda: pa.scalar(format_item())
            )
        except Exception as exc:
            reason = str(exc) or type(exc).__name__
            self._detail_status.update(f"Read error: {escape_controls(reason)}")
            return
        self._switcher.current = self._reader.id
        width = (
            self._switcher.content_size.width
            - self._reader.styles.scrollbar_size_vertical
        )
        self._reader.show(value, width=max(1, width))
        self._reader.focus(scroll_visible=False)
        self._hints.update("← → Sections    ↑ ↓ Scroll    Backspace Back    Esc Close")

    def action_back(self) -> None:
        """Restore the parent list at its retained position."""
        if self._switcher.visible_content in (self._reader, self._detail_status):
            self.action_section(0)
        elif self._switcher.visible_content is self._columns:
            self._group = None
            self.action_section(0)
