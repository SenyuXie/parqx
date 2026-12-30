"""Read-only Parquet metadata for a ready source tab."""

import asyncio
from concurrent.futures import Executor
from typing import ClassVar

from textual import work
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Static

from parqx.data.parquet import ParquetSource
from parqx.metadata_report import overview_table
from parqx.tui.cell_formatter import escape_controls


class MetadataDialog(ModalScreen[None]):
    """Keep the underlying table and its value browser mounted and untouched."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "dismiss", "Close", show=False, priority=True)
    ]

    DEFAULT_CSS = """
    MetadataDialog {
        align: center middle;
        & > VerticalScroll {
            width: 52;
            max-width: 95%;
            height: auto;
            max-height: 90%;
            padding: 1 2;
            border: round $primary;
            background: $surface;
        }
        #metadata-title {
            color: $accent;
            text-style: bold;
            margin-bottom: 1;
        }
    }
    """

    def __init__(
        self, source_title: str, source: ParquetSource, executor: Executor | None
    ) -> None:
        """Capture the initiating source and its worker pool."""
        super().__init__()
        self._source_title = source_title
        self._source = source
        self._executor = executor
        self._body = Static("Loading overview…", id="overview", markup=False)

    def compose(self) -> ComposeResult:
        """Identify the file while its footer is being read."""
        with VerticalScroll() as dialog:
            dialog.border_subtitle = "Esc Close"
            yield Static(
                f"Metadata · {escape_controls(self._source_title)}",
                id="metadata-title",
                markup=False,
            )
            yield self._body

    @work(description="Inspect Parquet metadata")
    async def on_mount(self) -> None:
        """Load only on request and keep any read failure inside this dialog."""
        try:
            overview = await asyncio.get_running_loop().run_in_executor(
                self._executor, self._source.read_overview
            )
        except Exception as exc:
            reason = str(exc) or type(exc).__name__
            self._body.update(f"Read error: {escape_controls(reason)}")
        else:
            table = overview_table(overview)
            table.expand = True
            self._body.update(table)
