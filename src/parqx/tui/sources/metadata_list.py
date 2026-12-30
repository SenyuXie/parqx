"""A keyboard-navigable metadata section with one line per stored item."""

from collections.abc import Callable, Sequence
from functools import partial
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
        search_path: Callable[[Item], tuple[str, ...]] | None = None,
        empty_message: str = "No entries.",
    ) -> None:
        """Reserve proportional column widths with a fixed heading row."""
        super().__init__(id=id)
        self._headings = headings
        self._weights = weights
        self._format_row = format_row
        self._format_details = format_details
        self._search_path = search_path
        self._empty_message = empty_message
        self._items: tuple[Item, ...] = ()
        self._matches: Sequence[int] = ()
        self._original: tuple[tuple[Item, ...], int, int] | None = None
        self.filter_text = ""
        self._cursor = 0

    def load(self, items: tuple[Item, ...]) -> None:
        """Attach the file's items without preformatting their contents."""
        self._original = None
        self.filter_text = ""
        self._set_rows(items, range(len(items)))

    def _set_rows(
        self,
        items: tuple[Item, ...],
        matches: Sequence[int],
        cursor: int = 0,
        top: int = 0,
    ) -> None:
        self._items = items
        self._matches = matches
        self._cursor = cursor
        self.virtual_size = Size(1, max(1, len(items)) + 1)
        # A short result may still have its scrollbar hidden during restoration.
        self.scroll_to(y=top, animate=False, force=True, immediate=True)
        self.refresh()

    @property
    def searchable(self) -> bool:
        """Only lists of named fields or keys can be filtered."""
        return self._search_path is not None

    @property
    def filtering(self) -> bool:
        """Keep the original position while opening and closing details."""
        return self._original is not None

    def start_filter(self) -> None:
        """Remember the position before the input changes the viewport."""
        if self._original is None:
            self._original = self._items, self._cursor, self.scroll_offset.y

    def filter_rows(self, text: str) -> None:
        """Keep ancestors as context and move only among actual matches."""
        if self._original is None or self._search_path is None:
            return
        items, _, _ = self._original
        self.filter_text = text
        if not text:
            self._set_rows(items, range(len(items)))
            return
        needle = text.casefold()
        # Stored paths are in depth-first order. Track ancestors by position
        # so even repeated field names keep their own parents.
        ancestors: list[int] = []
        visible: dict[int, bool] = {}
        for index, item in enumerate(items):
            path = self._search_path(item)
            del ancestors[len(path) - 1 :]
            if needle in path[-1].casefold():
                for parent in ancestors:
                    visible.setdefault(parent, False)
                visible[index] = True
            ancestors.append(index)
        matches = [i for i, match in enumerate(visible.values()) if match]
        self._set_rows(tuple(items[i] for i in visible), matches)
        self._reveal()

    def clear_filter(self) -> None:
        """Restore the list, selection and viewport from before filtering."""
        if self._original is not None:
            items, cursor, top = self._original
            self._original = None
            self.filter_text = ""
            self._set_rows(items, range(len(items)), cursor, top)

    @property
    def _highlight(self) -> int:
        return self._matches[self._cursor] if self._matches else 0

    @property
    def selected(self) -> Item | None:
        """Return the highlighted item in this section."""
        return self._items[self._highlight] if self._matches else None

    def detail_formatter(self) -> Callable[[], str] | None:
        """Capture the highlighted item so formatting never reads live UI state."""
        if self._format_details is not None and (item := self.selected) is not None:
            return partial(self._format_details, item)
        return None

    def action_move(self, delta: int) -> None:
        """Move within the section and keep the selection below the header."""
        self._cursor = max(0, min(self._cursor + delta, len(self._matches) - 1))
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
            top = max(self.scroll_offset.y, self._highlight - self.size.height + 2)
            # The scrollbar may still be hidden after an empty filter result.
            self.scroll_to(
                y=min(top, self._highlight), animate=False, force=True, immediate=True
            )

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
            if index == self._highlight:
                style += self.get_component_rich_style("metadata-list--highlighted")
        elif index == 0:
            return Strip(
                [
                    Segment(
                        "No matches." if self.filtering else self._empty_message, style
                    )
                ]
            ).adjust_cell_length(width, style)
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
