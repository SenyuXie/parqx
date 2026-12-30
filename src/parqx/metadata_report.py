"""Rich presentation shared by the Metadata dialog and terminal report."""

from collections.abc import Iterable
from dataclasses import dataclass

from rich.cells import cell_len, chop_cells
from rich.console import Console, ConsoleOptions, RenderResult
from rich.filesize import pick_unit_and_suffix
from rich.measure import Measurement
from rich.segment import Segment
from rich.table import Table
from rich.text import Text

from parqx.data.key_value import KeyValue
from parqx.data.metadata import ParquetMetadata
from parqx.data.row_groups import ColumnChunk, RowGroup
from parqx.data.schema import SchemaNode
from parqx.tui.cell_formatter import escape_controls


def _file_size(size: int) -> str:
    unit, suffix = pick_unit_and_suffix(
        size, ["B", "KiB", "MiB", "GiB", "TiB", "PiB", "EiB"], 1024
    )
    if unit == 1:
        return f"{size} B"
    return f"{size / unit:.2f} {suffix} ({size:,} B)"


def overview_table(overview: ParquetMetadata) -> Table:
    """Show whole-file counts with the original writer string."""
    table = Table.grid(padding=(0, 3))
    table.title = "Overview"
    table.title_style = "bold"
    table.title_justify = "left"
    table.add_column(style="dim")
    table.add_column(justify="right", overflow="fold")
    table.add_row("File size", _file_size(overview.file_size_bytes))
    table.add_row("Rows", f"{overview.num_rows:,}")
    table.add_row("Columns", f"{overview.num_columns:,}")
    table.add_row("Row groups", f"{overview.num_row_groups:,}")
    writer = overview.created_by
    table.add_row(
        "Created By", Text("—" if writer is None else escape_controls(writer))
    )
    return table


SCHEMA_HEADINGS = ("Field", "Physical", "Logical", "Repetition")
GROUP_HEADINGS = ("Group", "Rows", "Compressed size", "Compression")
COLUMN_HEADINGS = ("Field path", "Min", "Max", "Null Count")
ENTRY_HEADINGS = ("Key", "Value")
NO_ENTRIES = "No key-value metadata."


def schema_row(node: SchemaNode) -> tuple[str, ...]:
    """Indent the original field name within its expanded parent groups."""
    name = "  " * (len(node.path) - 1) + escape_controls(node.path[-1])
    return (
        name,
        node.physical_type or "—",
        escape_controls(node.logical_type or "—"),
        node.repetition,
    )


def group_row(group: RowGroup) -> tuple[str, ...]:
    """Describe the stored chunks in one row group."""
    return (
        str(group.id),
        f"{group.num_rows:,}",
        _file_size(group.compressed_size_bytes),
        group.compression,
    )


def column_row(
    column: ColumnChunk, *, preview: bool = True
) -> tuple[str, str, str, str]:
    """Keep bounds on one line in previews and preserve line breaks in full."""
    stats = column.statistics
    return (
        " → ".join(escape_controls(name) for name in column.path),
        _entry_text(stats.min, preview=preview),
        _entry_text(stats.max, preview=preview),
        "—" if stats.null_count is None else f"{stats.null_count:,}",
    )


def _entry_text(value: str | bytes | None, *, preview: bool) -> str:
    if value is None:
        return "—"
    if value == "":
        return '""'
    # Bound work even when a writer stores a large binary or text payload.
    clipped = preview and len(value) > 160
    if clipped:
        value = value[:160]
    if isinstance(value, bytes):
        text = f"binary 0x{value.hex()}"
    else:
        separator = "\\n" if preview else "\n"
        text = separator.join(
            escape_controls(line) for line in value.replace("\r\n", "\n").split("\n")
        )
        if text in ('""', "—") or text.startswith(("binary 0x", "text ")):
            text = f"text {text}"
    return text + ("…" if clipped else "")


def entry_row(entry: KeyValue, *, preview: bool = True) -> tuple[str, str]:
    """Keep stored text literal and identify binary keys and values explicitly."""
    return _entry_text(entry.key, preview=preview), _entry_text(
        entry.value, preview=preview
    )


def _section_table(
    title: str,
    headings: tuple[str, ...],
    rows: Iterable[tuple[str, ...]],
    *,
    numeric: tuple[int, ...] = (),
) -> Table:
    table = Table(
        title=title, title_justify="left", title_style="bold", box=None, pad_edge=False
    )
    for index, heading in enumerate(headings):
        table.add_column(heading, justify="right" if index in numeric else "left")
    for row in rows:
        table.add_row(
            *(
                Text(cell, overflow="fold") if index in numeric else _LiteralCell(cell)
                for index, cell in enumerate(row)
            )
        )
    return table


@dataclass(frozen=True, slots=True)
class _LiteralCell:
    """Fold by terminal cells without Rich word wrapping away significant spaces."""

    value: str

    def __rich_measure__(
        self, console: Console, options: ConsoleOptions
    ) -> Measurement:
        return Measurement(0, max(map(cell_len, self.value.split("\n"))))

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        for line in self.value.split("\n"):
            for part in chop_cells(line, max(1, options.max_width)) or [line]:
                yield Segment(part)
                yield Segment.line()


def _entry_table(entries: tuple[KeyValue, ...], full: bool) -> Table:
    table = Table(box=None, pad_edge=False, expand=True)
    for heading, ratio in zip(ENTRY_HEADINGS, (1, 2), strict=True):
        table.add_column(heading, ratio=ratio, no_wrap=not full)
    for entry in entries:
        table.add_row(
            *(
                _LiteralCell(cell)
                if full
                else Text(cell, overflow="ellipsis", no_wrap=True)
                for cell in entry_row(entry, preview=not full)
            )
        )
    return table


def print_report(
    console: Console, path: str, metadata: ParquetMetadata, *, full: bool
) -> None:
    """Print a titled report, keeping file content literal at any width."""
    console.print(Text(f"Metadata · {escape_controls(path)}", style="bold"))
    console.print(overview_table(metadata))
    console.print()
    console.print(
        _section_table("Schema", SCHEMA_HEADINGS, map(schema_row, metadata.schema))
    )
    console.print()
    console.print(
        _section_table(
            "Row Groups",
            GROUP_HEADINGS,
            map(group_row, metadata.row_groups),
            numeric=(0, 1, 2),
        )
    )
    if full:
        for group in metadata.row_groups:
            console.print()
            console.print(
                _section_table(
                    f"Column Statistics · Row Group {group.id}",
                    (*COLUMN_HEADINGS, "Codec"),
                    (
                        (*column_row(column, preview=False), column.compression)
                        for column in group.columns
                    ),
                    numeric=(3,),
                )
            )
    console.print()
    console.print("Key-Value", style="bold")
    if metadata.key_value_metadata:
        console.print(_entry_table(metadata.key_value_metadata, full))
    else:
        console.print(NO_ENTRIES)
