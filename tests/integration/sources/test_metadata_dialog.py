"""Inspect a source's Parquet metadata without changing the browsing session."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Event
from typing import Any
from unittest.mock import patch

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from textual.containers import Vertical
from textual.pilot import Pilot
from textual.scroll_view import ScrollView
from textual.widgets import Input, Static, TabbedContent

from parqx.config import ParqxConfig
from parqx.data.metadata import ParquetMetadata
from parqx.data.parquet import ParquetSource
from parqx.data.view import PageCache
from parqx.tui.app import Parqx
from parqx.tui.sources.tree import SourcesTree
from parqx.tui.table.arrow_table import ArrowTable
from parqx.tui.table.view import TableView
from parqx.tui.values.document import ScalarDocument
from parqx.tui.values.reader import ScalarReader
from tests.helpers import (
    assert_iris_overview,
    assert_iris_statistics,
    open_query,
    pause_indexing,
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
    inspect = ParquetSource.read_metadata

    def delayed_fetch(connection: duckdb.DuckDBPyConnection) -> tuple[Any, ...] | None:
        row = fetchone(connection)
        started.set()
        assert release.wait(timeout=15)
        if failure is not None:
            raise failure
        return row

    def observed_read(source: ParquetSource) -> ParquetMetadata:
        # Wait for the whole read, including cleanup and the final source check.
        try:
            return inspect(source)
        finally:
            finished.set()

    try:
        with (
            patch.object(ParquetSource, "read_metadata", observed_read),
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
    assert "Overview" in visible_text(pilot.app.screen.query_one("#sections", Static))
    assert_iris_overview(report)
    return report


async def open_section(pilot: Pilot[Any], section: str, *keys: str) -> ScrollView:
    await pilot.press("m")
    overview = pilot.app.screen.query_one("#overview", Static)
    await wait_for(lambda: "Created By" in visible_text(overview), pilot)
    await pilot.press(*keys)
    view = pilot.app.screen.query_one(section, ScrollView)
    assert view.has_focus
    return view


async def read_to_end(pilot: Pilot[Any], reader: ScalarReader, last: str) -> None:
    assert reader.has_focus
    assert reader.max_scroll_x == 0
    assert reader.max_scroll_y > 0
    await pilot.press("end")
    await wait_for(lambda: last in visible_text(reader), pilot)
    assert reader.scroll_y == reader.max_scroll_y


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
        dialog = app.screen.query_one("#metadata-dialog", Vertical)
        title = dialog.query_one("#metadata-title", Static)
        assert visible_text(title) == "Metadata · iris.parquet"
        assert dialog.region.center == pytest.approx((40, 12), abs=1)
        await pilot.press("escape")
        assert table.has_focus
        assert await open_iris_overview(pilot) == report


async def test_long_duplicate_names_keep_the_sql_suffix_and_close_hint(
    tmp_path: Path, small_parquet: Path
) -> None:
    name = "report-" + "x" * 180 + "-sales.parquet"
    paths = [tmp_path / folder / name for folder in ("one", "two")]
    for path in paths:
        path.parent.mkdir()
        path.write_bytes(small_parquet.read_bytes())
    app = Parqx(paths)
    async with app.run_test(size=(80, 24)) as pilot:
        tabs = app.query_one(TabbedContent)
        await wait_for(lambda: len(tabs.query(ArrowTable)) == 2, pilot)
        for source_id, suffix in (("source-1", 'sales")'), ("source-2", 'sales_2")')):
            tabs.active = source_id
            await wait_for(
                lambda: tabs.active_pane is not None and tabs.active_pane.display, pilot
            )
            tabs.get_pane(source_id).query_one(ArrowTable).focus()
            await pilot.press("m")
            dialog = app.screen.query_one("#metadata-dialog", Vertical)
            title = visible_text(dialog.query_one("#metadata-title", Static))
            assert title.startswith("Metadata · report-")
            assert title.endswith(suffix)
            hints = dialog.query_one("#hints", Static)
            assert dialog.content_region.contains_region(hints.region)
            assert "Esc Close" in visible_text(hints)
            await pilot.press("escape")


async def test_empty_source_needs_no_rows_or_selection(empty_parquet: Path) -> None:
    app = Parqx([empty_parquet])
    async with app.run_test() as pilot:
        await wait_for(lambda: isinstance(app.focused, ArrowTable), pilot)
        await pilot.press("m")
        body = app.screen.query_one("#overview", Static)
        await wait_for(lambda: "Rows 0" in visible_text(body), pilot)
        assert "Columns 3" in visible_text(body)
        await pilot.press("right")
        schema = app.screen.query_one("#schema", ScrollView)
        assert schema.has_focus
        assert schema.render_line(2).text.split() == ["profile", "—", "—", "OPTIONAL"]
        assert schema.render_line(3).text.startswith("  name")
        assert schema.render_line(4).text.split() == [
            "active",
            "BOOLEAN",
            "—",
            "OPTIONAL",
        ]
        await pilot.press("down", "down", "enter")
        details = app.screen.query_one(ScalarReader)
        assert "profile → name" in visible_text(details)
        assert "BYTE_ARRAY" in visible_text(details)
        await pilot.press("escape")
        assert not app.screen.is_modal


async def test_long_schema_paths_wrap_and_preserve_the_highlight(
    tmp_path: Path,
) -> None:
    path = tmp_path / "wide.parquet"
    field = "[bold]a.b[/bold]\x1b" + "界" * 800 + "last"
    columns = {f"field_{i}": [i] for i in range(50)}
    pq.write_table(pa.table({**columns, field: [1]}), path)
    app = Parqx([path])
    async with app.run_test(size=(80, 24)) as pilot:
        await wait_for_source_table(app, pilot)
        schema = await open_section(pilot, "#schema", "right")
        await pilot.press("pagedown")
        assert schema.scroll_offset.y > 0
        await pilot.press("pageup")
        assert schema.scroll_offset.y == 0
        await pilot.press("end")
        top = schema.scroll_offset.y
        assert top > 0
        assert "…" in schema.render_line(schema.size.height - 1).text
        await pilot.press("left", "right", "enter")
        reader = app.screen.query_one(ScalarReader)
        assert r"[bold]a.b[/bold]\x1b" in visible_text(reader)
        await read_to_end(pilot, reader, "last")
        assert "Backspace" in visible_text(app.screen.query_one("#hints", Static))
        await pilot.press("backspace")
        assert schema.has_focus
        assert schema.scroll_offset.y == top
        await pilot.press("up", "enter")
        assert "field_49" in visible_text(reader)
        await pilot.press("backspace", "home", "enter")
        assert "field_0" in visible_text(reader)


async def test_schema_filter_keeps_ancestors_and_restores_the_original_field(
    empty_parquet: Path,
) -> None:
    app = Parqx([empty_parquet])
    async with app.run_test(size=(80, 24)) as pilot:
        await wait_for(lambda: isinstance(app.focused, ArrowTable), pilot)
        schema = await open_section(pilot, "#schema", "right")
        await pilot.press("end", "/", "A", "x", "z")
        search = app.screen.query_one(Input)
        assert search.has_focus
        assert "No matches." in visible_text(schema)
        await pilot.press("enter")
        assert search.has_focus
        await pilot.press("left", "backspace", "right", "backspace")
        assert search.value == "A"
        assert [schema.render_line(i).text.split()[0] for i in range(1, 4)] == [
            "profile",
            "name",
            "active",
        ]
        await pilot.press("down", "enter")
        reader = app.screen.query_one(ScalarReader)
        assert "profile → active" in visible_text(reader)
        await pilot.press("backspace")
        assert search.has_focus
        assert search.value == "A"
        await pilot.press("up", "enter")
        assert "profile → name" in visible_text(reader)
        await pilot.press("backspace", "escape")
        assert schema.has_focus
        assert not search.display
        await pilot.press("enter")
        assert "note" in visible_text(reader)
        await pilot.press("escape")
        assert not app.screen.is_modal


async def test_correcting_a_schema_filter_reveals_the_nested_match(
    tmp_path: Path,
) -> None:
    path = tmp_path / "nested.parquet"
    # The ancestors alone fill the filtered viewport at 80 by 24.
    value: dict[str, object] = {"zip": 12345}
    for depth in range(7):
        value = {f"level_{depth}": value}
    pq.write_table(pa.table({"address": [value]}), path)
    app = Parqx([path])
    async with app.run_test(size=(80, 24)) as pilot:
        await wait_for_source_table(app, pilot)
        schema = await open_section(pilot, "#schema", "right")
        await pilot.press("/", "z", "q")
        assert "No matches." in visible_text(schema)
        await pilot.press("backspace")
        assert "zip" in visible_text(schema)
        await pilot.press("enter")
        assert "zip" in visible_text(app.screen.query_one(ScalarReader))


async def test_keyboard_filter_journey_at_80_columns(tmp_path: Path) -> None:
    path = tmp_path / "wide.parquet"
    pq.write_table(
        pa.table(
            {f"field_{i}": [i] for i in range(60)},
            metadata=[
                ("tag", "first"),
                ("tag", "second"),
                ("notes", "tag" + "界" * 1200 + "\nEND OF NOTES"),
            ],
        ),
        path,
    )
    app = Parqx([path])
    async with app.run_test(size=(80, 24)) as pilot:
        table = await wait_for_source_table(app, pilot)
        await pilot.press("m")
        overview = app.screen.query_one("#overview", Static)
        await wait_for(lambda: "Columns 60" in visible_text(overview), pilot)
        search = app.screen.query_one(Input)
        await pilot.press("/")
        assert not search.display
        await pilot.press("right", "end", "up")
        schema = app.screen.query_one("#schema", ScrollView)
        offset = schema.scroll_offset
        assert offset.y > 0
        await pilot.press("/", "3", "0", "enter")
        reader = app.screen.query_one(ScalarReader)
        assert "field_30" in visible_text(reader)
        await pilot.press("backspace", "escape")
        assert schema.has_focus
        assert schema.scroll_offset == offset
        await pilot.press("enter")
        assert "field_58" in visible_text(reader)
        await pilot.press("backspace", "right", "/")
        assert not search.display
        await pilot.press("enter", "end", "up")
        columns = app.screen.query_one("#column-statistics", ScrollView)
        prior = columns.scroll_offset
        assert prior.y > 0
        await pilot.press("/", "D", "_", "2", "down", "enter")
        assert "field_20" in visible_text(reader)
        assert "Min 20" in visible_text(reader)
        await pilot.press("backspace")
        assert search.has_focus
        assert search.value == "D_2"
        await pilot.press("escape")
        assert columns.scroll_offset == prior
        await pilot.press("backspace", "right", "/", "T", "a", "g")
        entries = app.screen.query_one("#key-value", ScrollView)
        assert entries.render_line(1).text.split() == ["tag", "first"]
        assert entries.render_line(2).text.split() == ["tag", "second"]
        assert not entries.render_line(3).text.strip()
        await pilot.press("escape", "/", "n", "o", "t", "enter")
        await read_to_end(pilot, reader, "END OF NOTES")
        await pilot.press("escape")
        assert table.has_focus
        await pilot.press("m")
        assert not app.screen.query_one(Input).display
        assert app.screen.query_one("#summary").display
        reopened = app.screen.query_one("#overview", Static)
        await wait_for(lambda: "Columns 60" in visible_text(reopened), pilot)
        await pilot.press("right", "/")
        assert app.screen.query_one(Input).value == ""
        await pilot.press("escape", "escape")
        assert table.has_focus


async def test_row_group_shows_compressed_bytes_and_codec(iris_parquet: Path) -> None:
    app = Parqx([iris_parquet])
    async with app.run_test(size=(80, 24)) as pilot:
        await wait_for_source_table(app, pilot)
        groups = await open_section(pilot, "#row-groups", "right", "right")
        assert (
            " ".join(groups.render_line(1).text.split())
            == "0 150 1.84 KiB (1,885 B) SNAPPY"
        )
        await pilot.press("enter")
        columns = app.screen.query_one("#column-statistics", ScrollView)
        assert columns.has_focus
        assert_iris_statistics(visible_text(columns))
        await pilot.press("end", "enter")
        reader = app.screen.query_one(ScalarReader)
        assert reader.has_focus
        report = visible_text(reader)
        assert "variety" in report
        assert "BYTE_ARRAY" in report
        assert "UTF8" in report
        assert "SNAPPY" in report
        assert "Setosa" in report
        assert "Virginica" in report
        assert "Null Count 0" in report
        await pilot.press("backspace")
        assert columns.has_focus
        await pilot.resize_terminal(36, 24)
        summary = app.screen.query_one("#group-summary", Static)
        assert "1,885 B" in visible_text(summary)
        assert "SNAPPY" in visible_text(summary)
        await pilot.press("backspace")
        assert groups.has_focus


async def test_row_group_section_retains_selection_and_scroll(
    grouped_parquet: Path,
) -> None:
    app = Parqx([grouped_parquet])
    async with app.run_test(size=(80, 16)) as pilot:
        await wait_for_source_table(app, pilot)
        groups = await open_section(pilot, "#row-groups", "right", "right")
        first = groups.render_line(1)
        assert first.text.split()[:2] == ["0", "17"]
        await pilot.press("end")
        offset = groups.scroll_offset
        assert offset.y > 0
        await pilot.press("left", "right")
        assert groups.has_focus
        assert groups.scroll_offset == offset
        last = groups.render_line(groups.size.height - 1)
        assert last.text.split()[:2] == ["5", "15"]
        assert "Mixed" in last.text
        assert next(iter(last)).style == next(iter(first)).style
        await pilot.press("enter")
        columns = app.screen.query_one("#column-statistics", ScrollView)
        assert "Group 5" in visible_text(app.screen.query_one("#group-summary", Static))
        assert columns.render_line(1).text.split() == ["n", "85", "99", "0"]
        await pilot.press("end", "enter")
        reader = app.screen.query_one(ScalarReader)
        await pilot.press("end")
        assert "row-85" in visible_text(reader)
        assert "row-99" in visible_text(reader)
        await pilot.press("up")
        assert "GZIP" in visible_text(reader)
        await pilot.press("backspace", "backspace")
        assert groups.has_focus
        assert groups.scroll_offset == offset
        await pilot.press("enter", "enter", "escape")
        assert not app.screen.is_modal


async def test_column_statistics_preserve_missing_values_and_known_zero(
    statistics_parquet: Path,
) -> None:
    app = Parqx([statistics_parquet])
    async with app.run_test(size=(80, 24)) as pilot:
        await wait_for_source_table(app, pilot)
        columns = await open_section(
            pilot, "#column-statistics", "right", "right", "enter"
        )
        assert columns.render_line(1).text.split() == ["unbounded", "—", "—", "0"]
        assert columns.render_line(2).text.split() == ["omitted", "—", "—", "—"]
        await pilot.press("down", "down", "down", "enter")
        details = app.screen.query_one(ScalarReader)
        assert "03:25:45.123456789" in visible_text(details)


async def test_file_without_key_values_shows_an_empty_section(
    iris_parquet: Path,
) -> None:
    app = Parqx([iris_parquet])
    async with app.run_test() as pilot:
        await wait_for_source_table(app, pilot)
        entries = await open_section(pilot, "#key-value", "left")
        assert entries.render_line(1).text.strip() == "No key-value metadata."
        await pilot.press("enter")
        assert entries.has_focus


async def test_key_values_open_complete_literal_text_and_restore_position(
    entries_parquet: Path,
) -> None:
    app = Parqx([entries_parquet])
    async with app.run_test(size=(80, 24)) as pilot:
        await wait_for_source_table(app, pilot)
        entries = await open_section(pilot, "#key-value", "left")
        assert "binary 0x00ff" in entries.render_line(6).text
        await pilot.press("end", "up")
        offset = entries.scroll_offset
        assert offset.y > 0
        assert entries.render_line(entries.size.height - 2).text.rstrip().endswith("…")
        await pilot.press("enter")
        reader = app.screen.query_one(ScalarReader)
        assert reader.render_line(4).text.rstrip() == "[bold]你好[/bold]"
        assert reader.render_line(5).text.startswith(r"\x1b[31m")
        await read_to_end(pilot, reader, "END OF NOTES")
        await pilot.press("backspace")
        assert entries.has_focus
        assert entries.scroll_offset == offset
        await pilot.press("enter")
        assert reader.scroll_y == 0
        assert "notes" in visible_text(reader)


@asynccontextmanager
async def pending_detail(
    pilot: Pilot[Any], *, failure: Exception | None = None
) -> AsyncGenerator[None, None]:
    """Hold Arrow conversion of the selected item before indexing starts."""
    started, release, finished = Event(), Event(), Event()
    scalar = pa.scalar

    def delayed_scalar(value: str) -> pa.Scalar:
        started.set()
        try:
            assert release.wait(timeout=15)
            if failure is not None:
                raise failure
            return scalar(value)
        finally:
            finished.set()

    try:
        with patch.object(pa, "scalar", delayed_scalar):
            await pilot.press("enter")
            await wait_for(started.is_set, pilot)
        yield
        assert not finished.is_set()
    finally:
        release.set()
    await wait_for(finished.is_set, pilot)
    await pilot.pause()


async def test_detail_error_can_be_retried(entries_parquet: Path) -> None:
    app = Parqx([entries_parquet])
    async with app.run_test(size=(80, 24)) as pilot:
        await wait_for_source_table(app, pilot)
        entries = await open_section(pilot, "#key-value", "left")
        async with pending_detail(pilot, failure=ValueError("invalid value")):
            status = app.screen.query_one("#detail-status", Static)
            assert status.display
            assert "Loading" in visible_text(status)
        await wait_for(lambda: "invalid value" in visible_text(status), pilot)
        await pilot.press("backspace")
        assert entries.has_focus
        await pilot.press("enter")
        reader = app.screen.query_one(ScalarReader)
        await wait_for(lambda: "first" in visible_text(reader), pilot)


@pytest.mark.parametrize("return_keys", [("backspace",), ("right", "left")])
async def test_slow_details_cannot_replace_another_entry(
    entries_parquet: Path, return_keys: tuple[str, ...]
) -> None:
    app = Parqx([entries_parquet])
    async with app.run_test(size=(80, 24)) as pilot:
        await wait_for_source_table(app, pilot)
        entries = await open_section(pilot, "#key-value", "left")
        await pilot.press("end", "up")
        async with pending_detail(pilot):
            await pilot.press(*return_keys)
            assert entries.has_focus
            await pilot.press("home", "enter")
            reader = app.screen.query_one(ScalarReader)
            await wait_for(lambda: "first" in visible_text(reader), pilot)
        assert reader.has_focus
        assert "first" in visible_text(reader)


async def test_dismissed_detail_error_leaves_the_table_usable(
    entries_parquet: Path,
) -> None:
    app = Parqx([entries_parquet])
    async with app.run_test(size=(80, 24)) as pilot:
        table = await wait_for_source_table(app, pilot)
        await open_section(pilot, "#key-value", "left")
        await pilot.press("/", "n", "o", "t")
        async with pending_detail(pilot, failure=ValueError("late error")):
            await pilot.press("escape")
            assert table.has_focus
        assert table.has_focus
        assert not app.screen.is_modal


async def test_partial_detail_index_can_be_dismissed(
    entries_parquet: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = Parqx([entries_parquet])
    async with app.run_test(size=(80, 24)) as pilot:
        table = await wait_for_source_table(app, pilot)
        await open_section(pilot, "#key-value", "left")
        started, release = pause_indexing(monkeypatch, ScalarDocument)
        try:
            await pilot.press("end", "up", "enter")
            await wait_for(started.is_set, pilot)
            reader = app.screen.query_one(ScalarReader)
            assert reader.document is not None
            assert not reader.document.complete
            assert "[bold]你好[/bold]" in visible_text(reader)
            await pilot.press("escape")
            assert table.has_focus
        finally:
            release.set()


async def test_browsing_and_scrolling_skip_metadata_reads(iris_parquet: Path) -> None:
    app = Parqx([iris_parquet], config=ParqxConfig(page_rows=32))
    with patch.object(
        ParquetSource,
        "read_metadata",
        autospec=True,
        side_effect=ParquetSource.read_metadata,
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
