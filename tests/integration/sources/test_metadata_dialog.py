"""Inspect a source's Parquet metadata without changing the browsing session."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Event
from typing import Any
from unittest.mock import patch

import duckdb
import pytest
from textual.containers import VerticalScroll
from textual.pilot import Pilot
from textual.widgets import Input, Static, TabbedContent

from parqx.config import ParqxConfig
from parqx.data.metadata import ParquetOverview
from parqx.data.parquet import ParquetSource
from parqx.data.view import PageCache
from parqx.tui.app import Parqx
from parqx.tui.sources.tree import SourcesTree
from parqx.tui.table.arrow_table import ArrowTable
from parqx.tui.table.view import TableView
from tests.helpers import (
    assert_iris_overview,
    open_query,
    press_run_button,
    select_tab,
    visible_text,
    wait_for,
    wait_for_source_table,
)


@asynccontextmanager
async def pending_overview(
    pilot: Pilot[Any], *, failure: Exception | None = None
) -> AsyncGenerator[None, None]:
    """Hold the requested footer in DuckDB while the UI remains interactive."""
    started, release, finished = Event(), Event(), Event()
    fetchone = duckdb.DuckDBPyConnection.fetchone
    inspect = ParquetSource.read_overview

    def delayed_fetch(connection: duckdb.DuckDBPyConnection) -> tuple[Any, ...] | None:
        row = fetchone(connection)
        started.set()
        assert release.wait(timeout=15)
        if failure is not None:
            raise failure
        return row

    def observed_read(source: ParquetSource) -> ParquetOverview:
        # Wait for the whole read, including cleanup and the final source check.
        try:
            return inspect(source)
        finally:
            finished.set()

    try:
        with (
            patch.object(ParquetSource, "read_overview", observed_read),
            patch.object(duckdb.DuckDBPyConnection, "fetchone", delayed_fetch),
        ):
            await pilot.press("m")
            await wait_for(started.is_set, pilot)
        body = pilot.app.screen.query_one("#overview", Static)
        assert "Loading" in visible_text(body)
        yield
        assert not finished.is_set()
    finally:
        release.set()
    await wait_for(finished.is_set, pilot)


async def open_iris_overview(pilot: Pilot[Any]) -> str:
    await pilot.press("m")
    body = pilot.app.screen.query_one("#overview", Static)
    await wait_for(lambda: "DuckDB" in visible_text(body), pilot)
    report = visible_text(body)
    assert_iris_overview(report)
    return report


async def test_replaced_file_requires_reopening_the_source(
    small_parquet: Path, iris_parquet: Path
) -> None:
    replacement = small_parquet.with_name("replacement.parquet")
    replacement.write_bytes(iris_parquet.read_bytes())
    app = Parqx([small_parquet])
    async with app.run_test() as pilot:
        table = await wait_for_source_table(app, pilot)
        table.focus()
        async with pending_overview(pilot):
            replacement.replace(small_parquet)
        body = app.screen.query_one("#overview", Static)
        await wait_for(lambda: "Read error" in visible_text(body), pilot)
        assert "Reopen" in visible_text(body)
        assert "Rows" not in visible_text(body)
        await pilot.press("escape")
        assert table.has_focus
        assert table.row_count == 5

        await pilot.press("ctrl+w")
        await wait_for(lambda: not app.query(ArrowTable), pilot)
        app.action_toggle_sources()
        app.query_one(SourcesTree).focus()
        await pilot.press("home", "enter")
        reopened = await wait_for_source_table(app, pilot)
        reopened.focus()
        await open_iris_overview(pilot)


async def test_dismissed_inspection_does_not_block_uncached_rows(
    iris_parquet: Path,
) -> None:
    app = Parqx([iris_parquet], config=ParqxConfig(source_workers=1, page_rows=32))
    async with app.run_test() as pilot:
        table = await wait_for_source_table(app, pilot)
        cache = table.data
        assert isinstance(cache, PageCache)
        assert cache.peek(149, 0) is None
        table.focus()
        async with pending_overview(pilot):
            await pilot.press("escape", "ctrl+end")
            assert table.has_focus
            assert table.cursor_row == 149
            await wait_for(lambda: cache.peek(149, 0) is not None, pilot)


@pytest.mark.parametrize("fail", [False, True], ids=["late-success", "late-error"])
async def test_dismissed_inspection_cannot_disturb_another_file(
    small_parquet: Path, iris_parquet: Path, fail: bool
) -> None:
    app = Parqx([small_parquet, iris_parquet])
    async with app.run_test() as pilot:
        tabs = app.query_one(TabbedContent)
        await wait_for(lambda: len(tabs.query(ArrowTable)) == 2, pilot)
        first = tabs.get_pane("source-1").query_one(ArrowTable)
        second = tabs.get_pane("source-2").query_one(ArrowTable)
        first.focus()
        failure = duckdb.IOException("late read failure") if fail else None
        async with pending_overview(pilot, failure=failure):
            await pilot.press("escape", "down")
            assert first.has_focus
            assert first.cursor_row == 1
            await select_tab(tabs, "source-2", pilot)
            second.focus()
            report = await open_iris_overview(pilot)
            dialog = app.screen
            focused = app.focused
            assert focused is not None

        await pilot.pause()
        assert app.screen is dialog
        assert app.focused is focused
        assert visible_text(app.screen.query_one("#overview", Static)) == report
        await pilot.press("escape")
        assert second.has_focus


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (duckdb.IOException("footer unavailable"), "footer unavailable"),
        (TimeoutError(), "TimeoutError"),
    ],
)
async def test_inspection_failure_stays_in_dialog_and_reopening_retries(
    iris_parquet: Path, failure: Exception, reason: str
) -> None:
    app = Parqx([iris_parquet])
    async with app.run_test() as pilot:
        table = await wait_for_source_table(app, pilot)
        table.focus()
        await pilot.press("enter", "ctrl+end")
        browser = app.query_one(TableView).browser
        root = browser.root
        assert root is not None
        cursor, offset = table.cursor_coordinate, table.scroll_offset
        async with pending_overview(pilot, failure=failure):
            body = app.screen.query_one("#overview", Static)
        await wait_for(lambda: "Read error" in visible_text(body), pilot)
        assert reason in visible_text(body)
        assert app.screen.is_modal
        await pilot.press("escape")
        assert table.has_focus
        assert (table.cursor_coordinate, table.scroll_offset) == (cursor, offset)
        assert browser.root is root
        assert not app.load_errors

        await open_iris_overview(pilot)


async def test_open_overview_without_a_selection(iris_parquet: Path) -> None:
    app = Parqx([iris_parquet])
    async with app.run_test(size=(80, 24)) as pilot:
        table = await wait_for_source_table(app, pilot)
        assert app.query_one(TableView).browser.root is None
        table.focus()
        report = await open_iris_overview(pilot)
        assert app.screen.is_modal
        dialog = app.screen.query_one(VerticalScroll)
        title = dialog.query_one("#metadata-title", Static)
        assert visible_text(title) == "Metadata · iris.parquet"
        assert dialog.region.center == pytest.approx((40, 12), abs=1)
        await pilot.press("escape")
        assert table.has_focus
        assert await open_iris_overview(pilot) == report


async def test_empty_source_needs_no_rows_or_selection(empty_parquet: Path) -> None:
    app = Parqx([empty_parquet])
    async with app.run_test() as pilot:
        await wait_for(lambda: isinstance(app.focused, ArrowTable), pilot)
        await pilot.press("m")
        body = app.screen.query_one("#overview", Static)
        await wait_for(lambda: "Rows 0" in visible_text(body), pilot)
        assert "Columns 3" in visible_text(body)


async def test_browsing_and_scrolling_skip_overview_reads(iris_parquet: Path) -> None:
    app = Parqx([iris_parquet], config=ParqxConfig(page_rows=32))
    with patch.object(
        ParquetSource,
        "read_overview",
        autospec=True,
        side_effect=ParquetSource.read_overview,
    ) as read:
        async with app.run_test() as pilot:
            table = await wait_for_source_table(app, pilot)
            table.focus()
            await pilot.press("ctrl+end")
            await wait_for(
                lambda: (
                    isinstance(table.data, PageCache)
                    and table.data.peek(149, 0) is not None
                ),
                pilot,
            )
            read.assert_not_called()
            await pilot.press("m")
            await wait_for(lambda: read.called, pilot)


async def test_metadata_shortcut_stays_in_the_source_view(small_parquet: Path) -> None:
    app = Parqx([small_parquet])
    async with app.run_test() as pilot:
        table = await wait_for_source_table(app, pilot)
        table.focus()
        await pilot.press("/", "m")
        assert app.screen.query_one(Input).value == "m"
        await pilot.press("escape")

        app.action_toggle_sources()
        tree = app.query_one(SourcesTree)
        tree.focus()
        await pilot.press("m")
        assert tree.has_focus
        assert not app.screen.is_modal

        query = await open_query(app, pilot)
        await pilot.press("m")
        assert query.editor.text == "m"
        query.editor.load_text("SELECT 1")
        await press_run_button(query, pilot)
        await wait_for(lambda: query.table is not None, pilot)
        assert query.table is not None
        query.table.focus()
        await pilot.press("m", "enter", "tab", "m")
        assert query.view is not None
        assert query.view.browser.has_focus_within
        assert not app.screen.is_modal
