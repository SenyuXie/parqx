"""A keyboard-navigable metadata section with one line per stored item."""

from collections.abc import Callable
from typing import ClassVar

from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual.binding import Binding, BindingType
from textual.geometry import Size
from textual.scroll_view import ScrollView
from textual.strip import Strip


class MetadataList[Item](ScrollView):
    """Keep a section's cursor and render only the rows in its viewport."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("up", "move(-1)", show=False),
        Binding("down", "move(1)", show=False),
        Binding("pageup", "page(-1)", show=False),
        Binding("pagedown", "page(1)", show=False),
        Binding("home", "first", show=False),
        Binding("end", "last", show=False),
    ]

    COMPONENT_CLASSES: ClassVar[set[str]] = {"metadata-list--highlighted"}
    DEFAULT_CSS = """
    MetadataList {
        overflow-x: hidden;
        & > .metadata-list--highlighted {
            color: $block-cursor-foreground;
            background: $block-cursor-background;
            text-style: $block-cursor-text-style;
        }
    }
    """

    def __init__(
        self,
        id: str,
        headings: tuple[str, ...],
        weights: tuple[int, ...],
        format_row: Callable[[Item], tuple[str, ...]],
        *,
        format_details: Callable[[Item], str] | None = None,
        empty_message: str = "No entries.",
    ) -> None:
        """Reserve proportional column widths with a fixed heading row."""
        super().__init__(id=id)
        self._headings = headings
        self._weights = weights
        self._format_row = format_row
        self._format_details = format_details
        self._empty_message = empty_message
        self._items: tuple[Item, ...] = ()
        self._cursor = 0

    def load(self, items: tuple[Item, ...]) -> None:
        """Attach the file's items without preformatting their contents."""
        self._items = items
        self._cursor = 0
        self.scroll_to(y=0, animate=False, immediate=True)
        self.virtual_size = Size(1, max(1, len(items)) + 1)
        self.refresh()

    @property
    def selected(self) -> Item | None:
        """Return the highlighted item in this section."""
        return self._items[self._cursor] if self._items else None

    def details(self) -> str | None:
        """Format just the highlighted item on demand."""
        if self._format_details is not None and (item := self.selected) is not None:
            return self._format_details(item)
        return None

    def action_move(self, delta: int) -> None:
        """Move within the section and keep the selection below the header."""
        self._cursor = max(0, min(self._cursor + delta, len(self._items) - 1))
        self._reveal()
        self.refresh()

    def action_page(self, direction: int) -> None:
        """Move by one viewport of data rows."""
        self.action_move(direction * max(1, self.size.height - 1))

    def action_first(self) -> None:
        """Select the first item."""
        self.action_move(-self._cursor)

    def action_last(self) -> None:
        """Select the last item."""
        self.action_move(len(self._items))

    def on_resize(self) -> None:
        """Keep the selection visible when the window shrinks."""
        self._reveal()

    def _reveal(self) -> None:
        if self.size.height > 1:
            top = max(self.scroll_offset.y, self._cursor - self.size.height + 2)
            self.scroll_to(y=min(top, self._cursor), animate=False, immediate=True)

    def render_line(self, y: int) -> Strip:
        """Fit a single row in terminal cells, marking clipped text."""
        width = self.scrollable_content_region.width
        index = self.scroll_offset.y + y - 1
        style = self.rich_style
        if y == 0:
            cells = self._headings
            style += Style(bold=True, underline=True)
        elif index < len(self._items):
            cells = self._format_row(self._items[index])
            if index == self._cursor:
                style += self.get_component_rich_style("metadata-list--highlighted")
        elif index == 0:
            return Strip([Segment(self._empty_message, style)]).adjust_cell_length(
                width, style
            )
        else:
            return Strip.blank(width, style)

        available = max(0, width - 2 * (len(cells) - 1))
        total = sum(self._weights)
        parts: list[str] = []
        for value, weight in zip(cells, self._weights, strict=True):
            length = available * weight // total
            cell = Text(value)
            cell.truncate(length, overflow="ellipsis", pad=True)
            parts.append(cell.plain)
            available -= length
            total -= weight
        return Strip([Segment("  ".join(parts), style)]).adjust_cell_length(
            width, style
        )
