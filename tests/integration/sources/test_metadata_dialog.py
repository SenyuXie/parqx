"""Inspect a source's Parquet metadata without changing the browsing session."""

from pathlib import Path
from unittest.mock import patch

import pytest
from textual.containers import VerticalScroll
from textual.widgets import Input, Static

from parqx.config import ParqxConfig
from parqx.data.parquet import ParquetSource
from parqx.data.view import PageCache
from parqx.tui.app import Parqx
from parqx.tui.sources.tree import SourcesTree
from parqx.tui.table.arrow_table import ArrowTable
from parqx.tui.table.view import TableView
from tests.helpers import open_query, press_run_button, wait_for, wait_for_source_table


def visible_text(body: Static) -> str:
    lines = [body.render_line(y).text for y in range(body.size.height)]
    return " ".join(" ".join(lines).split())


async def test_open_overview_without_a_selection(iris_parquet: Path) -> None:
    app = Parqx([iris_parquet])
    async with app.run_test(size=(80, 24)) as pilot:
        table = await wait_for_source_table(app, pilot)
        assert app.query_one(TableView).browser.root is None
        table.focus()
        await pilot.press("m")
        assert app.screen.is_modal
        dialog = app.screen.query_one(VerticalScroll)
        assert dialog.border_title == "Metadata · iris.parquet"
        body = dialog.query_one(Static)
        await wait_for(lambda: "DuckDB" in visible_text(body), pilot)
        assert dialog.region.center == pytest.approx((40, 12), abs=1)
        report = visible_text(body)
        assert "Overview" in report
        assert "File size 2.39 KiB (2,446 B)" in report
        assert "Rows 150" in report
        assert "Columns 5" in report
        assert "Row groups 1" in report
        assert "Created By DuckDB" in report
        await pilot.press("escape")
        assert table.has_focus
        await pilot.press("m")
        reopened = app.screen.query_one(VerticalScroll).query_one(Static)
        await wait_for(lambda: "Overview" in visible_text(reopened), pilot)
        assert visible_text(reopened) == report


async def test_empty_source_needs_no_rows_or_selection(empty_parquet: Path) -> None:
    app = Parqx([empty_parquet])
    async with app.run_test() as pilot:
        await wait_for(lambda: isinstance(app.focused, ArrowTable), pilot)
        await pilot.press("m")
        body = app.screen.query_one(VerticalScroll).query_one(Static)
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
