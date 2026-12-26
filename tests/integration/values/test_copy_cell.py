"""Copy the current cell independently of the value browser."""

from pathlib import Path
from unittest.mock import patch

import pyarrow as pa
import pytest
from textual.app import App
from textual.widgets import Static

from parqx.data.view import DataPage, PageCache
from parqx.tui.app import Parqx
from parqx.tui.query.workspace import QueryWorkspace
from parqx.tui.table.arrow_table import ArrowTable
from parqx.tui.table.view import TableView
from tests.helpers import (
    open_query,
    press_run_button,
    run_query,
    wait_for,
    wait_for_source_table,
)


@pytest.mark.parametrize("query_result", [False, True], ids=["file", "sql"])
async def test_copy_full_cell_preserves_the_inspected_value(
    paged_values_parquet: Path, query_result: bool
) -> None:
    app = Parqx([paged_values_parquet])
    async with app.run_test(size=(120, 24), notifications=True) as pilot:
        table = await wait_for_source_table(app, pilot)
        if query_result:
            table = await run_query(
                app, pilot, "SELECT * FROM paged_values ORDER BY id"
            )
        view = table.parent
        assert isinstance(view, TableView)
        browser = view.browser
        table.focus()
        table.move_cursor(row=0, column=2)
        await pilot.press("enter", "tab", "pagedown", "escape", "down")
        position = browser.reader.scroll_y
        assert position > 0
        with patch.object(
            app, "copy_to_clipboard", wraps=app.copy_to_clipboard
        ) as copy:
            await pilot.press("y")
            copy.assert_called_once_with("row 1\n" + "read me\n" * 60)
        assert table.has_focus
        assert table.cursor_coordinate == (1, 2)
        assert browser.display
        assert browser.reader.text == "row 0\n" + "read me\n" * 60
        assert browser.reader.scroll_y == position
        toast = app.query_one("Toast.-information", Static)
        assert "Copy request sent" in str(toast.render())


async def test_copy_shortcut_is_only_active_on_a_visible_cell(
    small_parquet: Path,
) -> None:
    app = Parqx([small_parquet])
    async with app.run_test() as pilot:
        table = await wait_for_source_table(app, pilot)
        table.focus()
        await pilot.press("y")
        assert app.clipboard == "1"
        assert app.active_bindings["y"].binding.description == "Copy"
        await pilot.press("down")
        for _ in range(3):
            await pilot.press("c", "y")
            assert "y" not in app.active_bindings
        await pilot.press("c")
        assert "y" in app.active_bindings
        table.show_cursor = False
        await pilot.press("y")
        assert "y" not in app.active_bindings
        table.show_cursor = True
        await pilot.press("enter", "tab", "y")
        query = await open_query(app, pilot)
        await pilot.press("y")
        assert query.editor.text == "y"
        assert app.clipboard == "1"


async def test_empty_result_disables_copy_until_rows_return(
    small_parquet: Path,
) -> None:
    app = Parqx([small_parquet])
    async with app.run_test() as pilot:
        table = await run_query(app, pilot, "SELECT 42 WHERE false")
        query = app.query_one(QueryWorkspace)
        assert "y" not in app.active_bindings
        await pilot.press("y")
        assert app.clipboard == ""
        query.editor.load_text("SELECT 42")
        await press_run_button(query, pilot)
        await wait_for(lambda: table.row_count == 1, pilot)
        await pilot.press("y")
        assert app.clipboard == "42"


@pytest.mark.parametrize(
    ("sql", "reason"),
    [("SELECT [42]", "not supported"), ("SELECT repeat('x', 1048577)", "1 MiB")],
)
async def test_rejected_copy_explains_why_and_preserves_clipboard(
    small_parquet: Path, sql: str, reason: str
) -> None:
    app = Parqx([small_parquet])
    async with app.run_test() as pilot:
        await run_query(app, pilot, sql)
        app.copy_to_clipboard("previous")
        with patch.object(app, "notify") as notify:
            await pilot.press("y")
            assert reason in notify.call_args.args[0]
            assert notify.call_args.kwargs["severity"] == "warning"
        assert app.clipboard == "previous"


async def test_missing_page_needs_an_explicit_retry() -> None:
    data = pa.table({"value": ["available"]})
    table = ArrowTable(PageCache(data.schema, 1, cache_bytes=1024))
    app = App[None]()
    async with app.run_test() as pilot:
        await app.mount(table)
        table.focus()
        await wait_for(lambda: table.has_focus and table.size.height > 1, pilot)
        app.copy_to_clipboard("previous")
        with patch.object(app, "notify") as notify:
            await pilot.press("y")
            assert "retry" in notify.call_args.args[0].lower()
        assert app.clipboard == "previous"
        table.accept_page(DataPage(0, data))
        await pilot.pause()
        assert app.clipboard == "previous"
        await pilot.press("y")
        assert app.clipboard == "available"


async def test_terminal_write_failure_does_not_report_success(
    small_parquet: Path,
) -> None:
    app = Parqx([small_parquet])
    async with app.run_test() as pilot:
        table = await wait_for_source_table(app, pilot)
        table.focus()
        with (
            patch.object(app, "copy_to_clipboard", side_effect=OSError("write failed")),
            patch.object(app, "notify") as notify,
        ):
            await pilot.press("y")
            notify.assert_called_once()
            assert notify.call_args.kwargs["severity"] == "error"
        assert table.has_focus


async def test_scrolling_past_the_cell_hides_copy_until_it_returns(
    paged_values_parquet: Path,
) -> None:
    app = Parqx([paged_values_parquet])
    async with app.run_test(size=(60, 16)) as pilot:
        table = await wait_for_source_table(app, pilot)
        table.focus()

        def shows_copy() -> bool:
            return any("Copy" in str(key.render()) for key in app.query("FooterKey"))

        await wait_for(shows_copy, pilot)
        app.copy_to_clipboard("previous")
        for x, y in [(0, 1), (12, 0)]:
            table.scroll_to(x=x, y=y, animate=False, immediate=True)
            await pilot.press("y")
            assert app.clipboard == "previous"
            await wait_for(lambda: not shows_copy(), pilot)
            table.scroll_to(x=0, y=0, animate=False, immediate=True)
            await wait_for(shows_copy, pilot)
        await pilot.press("y")
        assert app.clipboard == "0"
