"""Inspect session schemas through the mounted application's shared sidebar."""

import gc
import weakref
from pathlib import Path
from threading import Event
from typing import Any
from unittest.mock import patch

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from textual.coordinate import Coordinate
from textual.widgets import TabbedContent

from parqx.data.duckdb import literal_path
from parqx.tui.app import Parqx
from parqx.tui.sources.tree import SourcesTree
from parqx.tui.table.arrow_table import ArrowTable
from tests.helpers import run_query, select_tab, toggle_sources, wait_for


@pytest.mark.parametrize("size", [(80, 24), (120, 40)])
async def test_sources_visibility_is_shared_and_returns_main_view_space(
    small_parquet: Path, size: tuple[int, int]
) -> None:
    other = small_parquet.with_name("orders_with_a_long_filename_and_schema.parquet")
    pq.write_table(
        pa.table({f"long_column_name_{index}": [index] for index in range(50)}), other
    )
    app = Parqx([small_parquet, other])
    async with app.run_test(size=size) as pilot:
        await wait_for(lambda: len(app.query(ArrowTable)) == 2, pilot)
        tabs = app.query_one(TabbedContent)
        sources = app.query_one(SourcesTree)
        assert not sources.display
        original_width = tabs.region.width
        await toggle_sources(
            app, pilot, expected_help="Show files, tables and column types"
        )
        assert sources.display
        assert sources.region.width > 0
        assert tabs.region.width < original_width
        assert sources.region.right <= tabs.region.x
        await select_tab(tabs, "source-2", pilot)
        assert sources.display
        sources.focus()
        await pilot.press("end", "right")
        await pilot.pause()
        assert sources.virtual_size.width > sources.content_size.width
        assert sources.show_horizontal_scrollbar
        assert sources.show_vertical_scrollbar
        await toggle_sources(app, pilot, expected_help="Hide the sources panel")
        assert not sources.display
        assert tabs.region.width == original_width


async def test_sidebar_keeps_duplicate_source_identity_and_schema_after_view_closes(
    tmp_path: Path,
) -> None:
    first = tmp_path / "one" / 'sales [report]-"items".parquet'
    second = tmp_path / "two" / first.name
    for path in (first, second):
        path.parent.mkdir()
    pq.write_table(pa.table({"id": [1], "name": ["Alice"]}), first)
    pq.write_table(pa.table({"amount": [2.5]}), second)
    app = Parqx([second, first, second])
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_for(lambda: len(app.query(ArrowTable)) == 2, pilot)
        app.action_toggle_sources()
        sources = app.query_one(SourcesTree)
        nodes = sources.root.children
        assert len(nodes) == 2
        assert [node.data for node in nodes] == ["source-1", "source-2"]
        assert [str(node.label) for node in nodes] == [
            f"{second.name}",
            f"{first.name}",
        ]
        assert [str(child.label) for child in nodes[0].children] == [
            f"Path: {second.resolve()}",
            'Table: "sales [report]-""items"""',
        ]
        assert [str(child.label) for child in nodes[0].children[1].children] == [
            "amount: double"
        ]
        assert [str(child.label) for child in nodes[1].children] == [
            f"Path: {first.resolve()}",
            'Table: "sales [report]-""items""_2"',
        ]
        assert [str(child.label) for child in nodes[1].children[1].children] == [
            "id: int64",
            "name: string",
        ]
        tabs = app.query_one(TabbedContent)
        table = tabs.get_pane("source-1").query_one(ArrowTable)
        cache = weakref.ref(table.data)
        await pilot.press("ctrl+w")
        await wait_for(lambda: not tabs.query("#source-1"), pilot)

        def released() -> bool:
            gc.collect()
            return cache() is None

        await wait_for(released, pilot)
        assert "amount: double" in [
            str(child.label) for child in nodes[0].children[1].children
        ]
        result = await run_query(
            app, pilot, 'SELECT amount FROM "sales [report]-""items"""'
        )
        assert result.get_cell_at(Coordinate(0, 0)).as_py() == 2.5
        assert not tabs.query("#source-1")


async def test_source_tree_uses_left_right_and_native_focus_without_table_actions(
    small_parquet: Path,
) -> None:
    app = Parqx([small_parquet])
    async with app.run_test() as pilot:
        await wait_for(lambda: bool(app.query(ArrowTable)), pilot)
        app.action_toggle_sources()
        sources = app.query_one(SourcesTree)
        table = app.query_one(ArrowTable)
        table.focus()
        await pilot.press("shift+tab", "shift+tab")
        assert sources.has_focus
        await pilot.press("home", "right")
        node = sources.root.children[0]
        assert node.is_expanded
        await pilot.press("right")
        assert sources.cursor_node is node.children[0]
        await pilot.press("left")
        assert sources.cursor_node is node
        await pilot.press("left")
        assert not node.is_expanded
        await pilot.press("right", "down", "down", "down", "h", "i", "z", "c")
        assert sources.cursor_node is not None
        assert str(sources.cursor_node.label) == "id: int64"
        assert table.show_header
        assert table.show_row_index
        assert not table.zebra_stripes
        assert table.cursor_type == "cell"
        app.action_toggle_sources()
        await wait_for(lambda: not sources.has_focus, pilot)
        assert not sources.display
        assert not sources.has_focus
        assert sources not in app.screen.focus_chain
        assert app.focused in app.screen.focus_chain


async def test_closed_loading_sources_finish_as_ready_or_failed_without_new_views(
    small_parquet: Path,
) -> None:
    pending = small_parquet.with_name("pending.parquet")
    failed = small_parquet.with_name("failed.parquet")
    pending.write_bytes(small_parquet.read_bytes())
    failed.write_text("Not a parquet file", encoding="utf-8")
    started = {path: Event() for path in (pending, failed)}
    release = Event()
    execute = duckdb.DuckDBPyConnection.execute

    def delayed_metadata(
        connection: duckdb.DuckDBPyConnection, query: str, parameters: Any = None
    ) -> duckdb.DuckDBPyConnection:
        for path, event in started.items():
            if "parquet_schema" in query and parameters[0] == literal_path(path):
                event.set()
                assert release.wait(timeout=15)
        return execute(connection, query, parameters)

    app = Parqx([pending, failed, small_parquet])
    with patch.object(duckdb.DuckDBPyConnection, "execute", delayed_metadata):
        async with app.run_test(size=(120, 40)) as pilot:
            try:
                await wait_for(
                    lambda: all(event.is_set() for event in started.values()), pilot
                )
                app.action_toggle_sources()
                sources = app.query_one(SourcesTree)
                pending_node, failed_node, _ = sources.root.children
                assert str(pending_node.label) == "pending.parquet (loading)"
                assert str(failed_node.label) == "failed.parquet (loading)"
                assert [
                    str(child.label) for child in pending_node.children[1].children
                ][-1] == "Loading schema…"
                sources.focus()
                await pilot.press("home", "right", "down", "enter")
                assert app.catalog.snapshot() == (app.catalog.get("source-3").spec,)
                tabs = app.query_one(TabbedContent)
                await pilot.press("ctrl+w")
                await wait_for(lambda: not tabs.query("#source-1"), pilot)
                await select_tab(tabs, "source-2", pilot)
                await pilot.press("ctrl+w")
                await wait_for(lambda: not tabs.query("#source-2"), pilot)
                sources.focus()
                release.set()
                await wait_for(
                    lambda: all(
                        entry.state != "loading" for entry in app.catalog.entries
                    ),
                    pilot,
                )
                assert sources.has_focus
                assert str(pending_node.label) == "pending.parquet"
                assert [
                    str(child.label) for child in pending_node.children[1].children
                ][-3:] == ["id: int64", "name: string", "score: double"]
                assert str(failed_node.label) == "failed.parquet (unavailable)"
                issue = app.load_errors[0]
                assert [str(child.label) for child in failed_node.children[1].children][
                    -1
                ] == f"Error: {issue.message}"
                assert app.catalog.get("source-2").schema is None
                assert tabs.tab_count == 1
                assert tabs.active == "source-3"
                result = await run_query(app, pilot, 'SELECT count(*) FROM "pending"')
                assert result.get_cell_at(Coordinate(0, 0)).as_py() == 5
                assert not tabs.query("#source-1, #source-2")
            finally:
                release.set()


async def test_metadata_arrival_preserves_sidebar_inspection_focus(
    small_parquet: Path,
) -> None:
    started, release = Event(), Event()
    execute = duckdb.DuckDBPyConnection.execute

    def delayed_metadata(
        connection: duckdb.DuckDBPyConnection, query: str, parameters: Any = None
    ) -> duckdb.DuckDBPyConnection:
        if "parquet_schema" in query:
            started.set()
            assert release.wait(timeout=15)
        return execute(connection, query, parameters)

    app = Parqx([small_parquet])
    with patch.object(duckdb.DuckDBPyConnection, "execute", delayed_metadata):
        async with app.run_test() as pilot:
            try:
                await wait_for(started.is_set, pilot)
                app.action_toggle_sources()
                sources = app.query_one(SourcesTree)
                sources.focus()
                await pilot.press("home", "right", "down")
                assert sources.cursor_node is not None
                assert (
                    str(sources.cursor_node.label) == f"Path: {small_parquet.resolve()}"
                )
                release.set()
                await wait_for(lambda: bool(app.query(ArrowTable)), pilot)
                assert sources.has_focus
                assert sources.cursor_node is not None
                assert (
                    str(sources.cursor_node.label) == f"Path: {small_parquet.resolve()}"
                )
            finally:
                release.set()
