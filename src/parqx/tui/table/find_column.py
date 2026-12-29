"""Find a top-level column in the current table's schema."""

from typing import ClassVar

import pyarrow as pa
from rich.cells import cell_len
from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical
from textual.geometry import Region, Size
from textual.screen import ModalScreen
from textual.scroll_view import ScrollView
from textual.strip import Strip
from textual.widgets import Input, Rule

from parqx.tui.cell_formatter import escape_controls


class ColumnMatches(ScrollView, can_focus=False):
    """Render only the visible matches, keeping original column positions."""

    COMPONENT_CLASSES: ClassVar[set[str]] = {"column-matches--highlighted"}

    DEFAULT_CSS = """
    ColumnMatches {
        overflow-x: hidden;
        & > .column-matches--highlighted {
            color: $block-cursor-foreground;
            background: $block-cursor-background;
            text-style: $block-cursor-text-style;
        }
    }
    """

    def __init__(self, schema: pa.Schema) -> None:
        """Index names without inspecting any table values."""
        super().__init__()
        self.schema = schema
        self._names = [name.casefold() for name in schema.names]
        self.filter_names("")

    def filter_names(self, query: str) -> None:
        """Start at the first match in schema order."""
        needle = query.casefold()
        self._matches = [i for i, name in enumerate(self._names) if needle in name]
        self._highlighted = 0
        self.virtual_size = Size(1, max(1, len(self._matches)))
        self.scroll_to(y=0, animate=False)
        self.refresh()

    @property
    def highlighted_column(self) -> int | None:
        """Original schema position of the selected match, if any."""
        return self._matches[self._highlighted] if self._matches else None

    def move(self, delta: int) -> None:
        """Move the highlight while the filter keeps keyboard focus."""
        if self._matches:
            self._highlighted = max(
                0, min(self._highlighted + delta, len(self._matches) - 1)
            )
            self._reveal_highlight()
            self.refresh()

    def on_resize(self) -> None:
        """Keep the highlighted result visible when the terminal shrinks."""
        self._reveal_highlight()

    def _reveal_highlight(self) -> None:
        self.scroll_to_region(
            Region(0, self._highlighted, 1, 1), animate=False, immediate=True
        )

    def render_line(self, y: int) -> Strip:
        """Render one candidate in the viewport."""
        width = self.scrollable_content_region.width
        line = self.scroll_offset.y + y
        if not self._matches and line == 0:
            style = self.rich_style + Style(dim=True)
            return Strip([Segment(" No matching columns", style)]).adjust_cell_length(
                width, style
            )
        if line >= len(self._matches):
            return Strip.blank(width, self.rich_style)
        index = self._matches[line]
        field = self.schema[index]
        style = self.rich_style + Style(meta={"column_match": index})
        if line == self._highlighted:
            style += self.get_component_rich_style("column-matches--highlighted")
        dim = style + Style(dim=True)
        number = f" {index + 1:>{len(str(len(self.schema)))}}  "
        name = Text(escape_controls(field.name))
        name.truncate(max(0, width - len(number)), overflow="ellipsis")
        kind = escape_controls(str(field.type))
        gap = width - len(number) - name.cell_len - cell_len(kind) - 1
        parts = [Segment(number, dim), Segment(name.plain, style)]
        if gap >= 2:
            parts.append(Segment(" " * gap + kind, dim))
        return Strip(parts).adjust_cell_length(width, style)


class FindColumn(ModalScreen[int]):
    """Choose a column by its original zero-based position."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", show=False, priority=True),
        Binding("up", "move(-1)", show=False, priority=True),
        Binding("down", "move(1)", show=False, priority=True),
    ]

    DEFAULT_CSS = """
    FindColumn {
        align: center middle;
        & > Vertical {
            offset-y: -25vh;
            constrain: inside;
            margin: 1 0;
            width: 72;
            max-width: 95%;
            height: 50vh;
            min-height: 5;
            padding: 0 1;
            border: round $primary;
            background: $surface;
        }
        Rule.-horizontal { margin: 0; color: $foreground 20%; }
    }
    """

    def __init__(self, schema: pa.Schema) -> None:
        """Create a fresh search for this table."""
        super().__init__()
        self.results = ColumnMatches(schema)
        self._invalidated = False

    def invalidate(self) -> None:
        """Discard an obsolete search without popping a covering command palette."""
        self._invalidated = True
        if self.is_active:
            self.dismiss()

    def on_screen_resume(self) -> None:
        """Close a search whose table was replaced under another screen."""
        if self._invalidated:
            self.dismiss()

    def compose(self) -> ComposeResult:
        """Keep input focus in the filter."""
        with Vertical() as dialog:
            dialog.border_title = "Find Column"
            # Reserve four lines for the two borders, search input and divider.
            dialog.styles.max_height = min(12, len(self.results.schema)) + 4
            yield Input(placeholder="Search column names", compact=True)
            yield Rule()
            yield self.results

    @on(Input.Changed)
    def _filter(self, event: Input.Changed) -> None:
        self.results.filter_names(event.value)

    def action_move(self, delta: int) -> None:
        """Navigate the matching columns."""
        self.results.move(delta)

    @on(Input.Submitted)
    def _confirm(self) -> None:
        if (column := self.results.highlighted_column) is not None:
            self.dismiss(column)

    def on_click(self, event: events.Click) -> None:
        """Accept the clicked candidate, including after scrolling."""
        column = event.style.meta.get("column_match")
        if isinstance(column, int):
            self.dismiss(column)

    def action_cancel(self) -> None:
        """Return without moving the table."""
        self.dismiss()
