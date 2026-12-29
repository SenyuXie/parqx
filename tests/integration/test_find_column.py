"""Find a data column by name in the focused table."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import pyarrow as pa
import pytest
from textual.app import App
from textual.containers import Vertical
from textual.pilot import Pilot
from textual.widgets import Input, Rule

from parqx.data.view import DataPage, PageCache
from parqx.tui.app import Parqx
from parqx.tui.table.arrow_table import ArrowTable, CursorType
from parqx.tui.table.find_column import ColumnMatches
from parqx.tui.table.view import TableView
from tests.helpers import open_query, run_query, wait_for, wait_for_source_table


@asynccontextmanager
async def mounted_table(table: ArrowTable) -> AsyncGenerator[Pilot[None], None]:
    app = App[None]()
    async with app.run_test(size=(80, 24)) as pilot:
        await app.mount(table)
        table.focus()
        await wait_for(lambda: table.has_focus and table.size.width > 0, pilot)
        yield pilot


async def test_file_column_search_preserves_the_cursor_and_inspected_value(
    small_parquet: Path,
) -> None:
    app = Parqx([small_parquet])
    async with app.run_test(size=(80, 24)) as pilot:
        table = await wait_for_source_table(app, pilot)
        table.focus()
        await pilot.press("enter", "down")
        browser = app.query_one(TableView).browser
        assert browser.display
        assert browser.root is not None
        root = browser.root
        assert app.active_bindings["slash"].binding.description == "Column"
        await pilot.press("/", "O", "r")
        assert isinstance(app.focused, Input)
        assert table.cursor_coordinate == (1, 0)
        await pilot.press("escape")
        assert table.has_focus
        assert table.cursor_coordinate == (1, 0)
        await pilot.press("/")
        assert isinstance(app.focused, Input)
        assert app.focused.value == ""
        await pilot.press("O", "r", "enter")
        assert table.has_focus
        assert table.cursor_coordinate == (1, 2)
        assert browser.display
        assert browser.root is root


async def test_sql_column_search_distinguishes_duplicates_and_ignores_nested_names(
    small_parquet: Path,
) -> None:
    app = Parqx([small_parquet])
    async with app.run_test(size=(120, 40)) as pilot:
        table = await run_query(
            app,
            pilot,
            "SELECT 1 AS id, {'id': 2} AS details, 3 AS id, 4 AS \"petal.id\"",
        )
        await pilot.press("/", "I", "d")
        choices = app.screen.query_one(ColumnMatches)
        assert choices.render_line(0).text.split() == ["1", "id", "int32"]
        assert choices.render_line(1).text.split() == ["3", "id", "int32"]
        assert choices.render_line(2).text.split() == ["4", "petal.id", "int32"]
        await pilot.press("down", "down", "up")
        assert isinstance(app.focused, Input)
        assert table.cursor_column == 0
        await pilot.press("enter")
        assert table.has_focus
        assert table.cursor_column == 2


@pytest.mark.parametrize("mode", ["cell", "column", "row", "none"])
async def test_match_aligns_left_without_changing_row_or_mode(mode: CursorType) -> None:
    table = ArrowTable(pa.table({f"col_{i:02}": [1, 2] for i in range(30)}))
    async with mounted_table(table) as pilot:
        table.move_cursor(row=1)
        table.cursor_type = mode
        await pilot.press("/", "1", "4", "enter")
        assert table.render_line(0).text.split()[0] == "col_14"
        assert table.cursor_type == mode
        assert table.cursor_coordinate == (1, 14 if mode in ("cell", "column") else 0)
        await pilot.press("i", "h", "/", "2", "9", "enter")
        assert not table.show_header
        assert not table.show_row_index
        assert table.scroll_x == table.max_scroll_x > 0


async def test_no_match_recovery_and_click_use_the_filtered_positions(
    small_parquet: Path,
) -> None:
    app = Parqx([small_parquet])
    async with app.run_test() as pilot:
        table = await wait_for_source_table(app, pilot)
        table.focus()
        await pilot.press("/", "down", "e", "z", "enter")
        assert isinstance(app.focused, Input)
        choices = app.screen.query_one(ColumnMatches)
        assert choices.render_line(0).text.strip() == "No matching columns"
        assert table.cursor_column == 0
        await pilot.press("backspace")
        assert choices.highlighted_column == 1
        assert choices.render_line(0).text.split()[:2] == ["2", "name"]
        assert await pilot.click(choices, offset=(5, 1))
        assert table.has_focus
        assert table.cursor_column == 2


async def test_empty_result_needs_visible_headers_and_at_least_one_column(
    small_parquet: Path,
) -> None:
    app = Parqx([small_parquet])
    async with app.run_test() as pilot:
        columns = ", ".join(f"{i} AS field_{i}" for i in range(30))
        table = await run_query(app, pilot, f"SELECT {columns} WHERE false")
        await pilot.press("/", "2", "9", "enter")
        assert table.cursor_coordinate == (0, 0)
        assert "field_29" in table.render_line(0).text
        table.cursor_type = "column"
        await pilot.press("/", "1", "5", "enter")
        assert table.cursor_column == 15
        assert table.render_line(0).text.split()[0] == "field_15"
        await pilot.press("right")
        assert table.cursor_column == 16
        await pilot.press("h", "/")
        assert not app.screen.is_modal
        assert "slash" not in app.active_bindings
        await pilot.press("h")
        assert "slash" in app.active_bindings
        table.replace_data(pa.table({}))
        await pilot.press("/")
        assert not app.screen.is_modal
        assert "slash" not in app.active_bindings


@pytest.mark.parametrize(
    ("keys", "expected"),
    [((), "field_13"), (("home",), "field_0"), (("right", "right"), "field_15")],
)
async def test_first_page_preserves_horizontal_navigation(
    keys: tuple[str, ...], expected: str
) -> None:
    data = pa.table(
        {f"field_{i}": ["a much longer string than the header"] for i in range(25)}
    )
    table = ArrowTable(PageCache(data.schema, 1, cache_bytes=4096))
    async with mounted_table(table) as pilot:
        await pilot.press("/", "1", "3", "enter")
        assert table.render_line(0).text.split()[0] == "field_13"
        if keys:
            await pilot.press(*keys)
        table.accept_page(DataPage(0, data))
        await pilot.pause()
        assert expected in table.render_line(0).text.split()


async def test_find_column_in_a_wide_schema_before_rows_load() -> None:
    names = [f"reading_{i:04}" for i in range(5000)]
    schema = pa.schema([(name, pa.int64()) for name in names])
    table = ArrowTable(PageCache(schema, 1, cache_bytes=4096))
    async with mounted_table(table) as pilot:
        await pilot.press("/", *(["down"] * 13))
        choices = pilot.app.screen.query_one(ColumnMatches)
        dialog = pilot.app.screen.query_one(Vertical)
        assert dialog.border_title == "Find Column"
        search = pilot.app.screen.query_one(Input).region
        divider = pilot.app.screen.query_one(Rule).region
        assert search.height == 1
        assert search.bottom == divider.y < divider.bottom == choices.region.y
        assert dialog.region.center == pytest.approx((40, 6), abs=1)
        assert choices.scroll_y > 0
        assert "reading_0013" in choices.render_line(choices.size.height - 1).text
        for width, height in [(60, 18), (44, 8)]:
            await pilot.resize_terminal(width, height)
            assert 0 < dialog.region.y < dialog.region.bottom <= height
            assert dialog.region.contains_region(choices.region)
            assert choices.size.height >= 1
            assert "reading_0013" in choices.render_line(choices.size.height - 1).text
        await pilot.press("4", "5", "6", "7")
        assert choices.render_line(0).text.split() == ["4568", "reading_4567", "int64"]
        await pilot.press("enter")
        assert table.cursor_column == 4567
        assert table.render_line(0).text.split()[0] == "reading_4567"


async def test_slash_belongs_to_the_table_only(small_parquet: Path) -> None:
    app = Parqx([small_parquet])
    async with app.run_test() as pilot:
        table = await wait_for_source_table(app, pilot)
        table.focus()
        await pilot.press("enter", "tab", "/")
        assert not app.screen.is_modal
        assert app.query_one(TableView).browser.has_focus_within
        query = await open_query(app, pilot)
        await pilot.press("1", "/", "2")
        assert query.editor.text == "1/2"
        assert not app.screen.is_modal


async def test_first_page_accounts_for_new_scrollbars_at_the_right_edge() -> None:
    data = pa.table(
        {"first": ["a" * 45] * 23, "second": ["b" * 45] * 23, "z": [1] * 23}
    )
    table = ArrowTable(PageCache(data.schema, 23, cache_bytes=4096))
    async with mounted_table(table) as pilot:
        await pilot.press("/", "z", "enter")
        assert table.cursor_column == 2
        table.accept_page(DataPage(0, data))
        await pilot.pause()
        assert table.scroll_x == table.max_scroll_x > 0
