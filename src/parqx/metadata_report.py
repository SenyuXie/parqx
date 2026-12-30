"""Rich presentation shared by the Metadata dialog and terminal report."""

from collections.abc import Iterable

from rich.console import Console
from rich.filesize import pick_unit_and_suffix
from rich.table import Table
from rich.text import Text

from parqx.data.metadata import ParquetMetadata
from parqx.data.row_groups import RowGroup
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


def _section_table(
    title: str,
    headings: tuple[str, ...],
    rows: Iterable[tuple[str, ...]],
    *,
    numeric: int = 0,
) -> Table:
    table = Table(
        title=title, title_justify="left", title_style="bold", box=None, pad_edge=False
    )
    for index, heading in enumerate(headings):
        table.add_column(heading, justify="right" if index < numeric else "left")
    for row in rows:
        table.add_row(*(Text(cell, overflow="fold") for cell in row))
    return table


def print_report(console: Console, path: str, metadata: ParquetMetadata) -> None:
    """Print a titled report, keeping file content literal at any width."""
    console.print(Text(f"Metadata · {escape_controls(path)}", style="bold"))
    console.print(overview_table(metadata))
    console.print(
        _section_table("Schema", SCHEMA_HEADINGS, map(schema_row, metadata.schema))
    )
    console.print(
        _section_table(
            "Row Groups", GROUP_HEADINGS, map(group_row, metadata.row_groups), numeric=3
        )
    )
