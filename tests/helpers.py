"""Shared UI actions; wait for observable state instead of fixed delays."""

import asyncio
from collections.abc import AsyncIterator, Callable
from typing import Any
from unittest.mock import Mock

import pytest
from textual.command import Command, CommandList, CommandPalette
from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import Button, Input, TabbedContent, Tabs

from parqx.data.view import PageCache
from parqx.tui.app import Parqx
from parqx.tui.query.workspace import QueryWorkspace
from parqx.tui.table.arrow_table import ArrowTable
from parqx.tui.values import document
from parqx.tui.values.document import ContainerDocument, ScalarDocument, index_document


def pause_indexing(
    patch: pytest.MonkeyPatch, document_type: type[ContainerDocument | ScalarDocument]
) -> tuple[asyncio.Event, asyncio.Event]:
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed(
        document: ContainerDocument | ScalarDocument,
    ) -> AsyncIterator[None]:
        if isinstance(document, document_type):
            started.set()
            await release.wait()
        async for progress in index_document(document):
            yield progress

    patch.setattr(document, "index_document", delayed)
    return started, release


def visible_text(body: Widget) -> str:
    """Read rendered text with column padding and line wrapping normalized."""
    lines = [body.render_line(y).text for y in range(body.size.height)]
    return " ".join(" ".join(lines).split())


def assert_iris_overview(report: str) -> None:
    """Both interfaces present the same stored values for the Iris sample."""
    assert "File size 2.39 KiB (2,446 B)" in report
    assert "Rows 150" in report
    assert "Columns 5" in report
    assert "Row groups 1" in report
    assert "Created By DuckDB" in report


def assert_iris_statistics(report: str) -> None:
    """The same recorded bounds must be visible in both human reports."""
    assert "sepal.length 4.3 7.9 0" in report
    assert "variety Setosa Virginica 0" in report


async def wait_for(predicate: Callable[[], bool], pilot: Pilot[Any]) -> None:
    """Wait for an observable worker result while pumping the UI."""
    async with asyncio.timeout(5):
        while not predicate():
            await pilot.pause()


async def wait_for_source_table(app: Parqx, pilot: Pilot[Any]) -> ArrowTable:
    """Wait for a single-source app to expose its first loaded cell."""
    await wait_for(lambda: bool(app.query(ArrowTable)), pilot)
    table = app.query_one(ArrowTable)
    await wait_for(
        lambda: isinstance(table.data, PageCache) and table.data.peek(0, 0) is not None,
        pilot,
    )
    return table


async def wait_for_query_error(
    notify: Mock, query: QueryWorkspace, pilot: Pilot[Any]
) -> str:
    await wait_for(lambda: notify.called and not query.running, pilot)
    assert notify.call_args is not None
    message = notify.call_args.args[0]
    assert isinstance(message, str)
    notify.assert_called_once_with(
        message, title="SQL error", severity="error", timeout=4, markup=False
    )
    return message


async def open_query(app: Parqx, pilot: Pilot[Any]) -> QueryWorkspace:
    await app.action_open_query()
    query = app.query_one("#results", TabbedContent).active_pane
    assert isinstance(query, QueryWorkspace)
    await wait_for(lambda: query.editor.has_focus, pilot)
    return query


async def open_sql_query(pilot: Pilot[Any]) -> QueryWorkspace:
    await pilot.press("ctrl+p")
    palette = pilot.app.screen
    assert isinstance(palette, CommandPalette)
    palette.query_one(Input).value = "Query"
    commands = palette.query_one(CommandList)

    def found() -> bool:
        if commands.option_count != 1:
            return False
        option = commands.get_option_at_index(0)
        return isinstance(option, Command) and option.hit.text == "SQL Query"

    await wait_for(found, pilot)
    await pilot.press("enter")
    await wait_for(lambda: not pilot.app.screen.is_modal, pilot)
    query = pilot.app.query_one(TabbedContent).active_pane
    assert isinstance(query, QueryWorkspace)
    await wait_for(lambda: query.editor.has_focus, pilot)
    return query


async def toggle_sources(app: Parqx, pilot: Pilot[Any], *, expected_help: str) -> None:
    await pilot.press("ctrl+p")
    palette = app.screen
    assert isinstance(palette, CommandPalette)
    palette.query_one(Input).value = "Sources"
    commands = palette.query_one(CommandList)
    await wait_for(lambda: commands.option_count == 1, pilot)
    option = commands.get_option_at_index(0)
    assert isinstance(option, Command)
    assert option.hit.help == expected_help
    await pilot.press("down", "enter")
    await wait_for(lambda: app.screen is not palette, pilot)


async def press_run_button(query: QueryWorkspace, pilot: Pilot[Any]) -> None:
    """Activate Run Query without moving the focus under test."""
    await wait_for(lambda: not query.run_button.disabled, pilot)
    query.run_button.press()
    await pilot.pause()


async def run_query(app: Parqx, pilot: Pilot[Any], sql: str) -> ArrowTable:
    query = await open_query(app, pilot)
    query.editor.load_text(sql)
    await press_run_button(query, pilot)
    await wait_for(lambda: query.table is not None and not query.running, pilot)
    table = query.query_one(ArrowTable)
    table.focus()
    await wait_for(lambda: table.has_focus, pilot)
    return table


async def select_tab(tabs: TabbedContent, pane_id: str, pilot: Pilot[Any]) -> None:
    """Switch through native input, including focus and activation messages."""
    assert await pilot.click(tabs.get_tab(pane_id))
    await wait_for(
        lambda: (
            tabs.active == pane_id
            and tabs.get_pane(pane_id).display
            and tabs.query_one(Tabs).has_focus
        ),
        pilot,
    )


async def confirm_query_close(app: Parqx, pilot: Pilot[Any]) -> None:
    """Explicitly confirm an already requested query-workspace discard."""
    await wait_for(lambda: app.screen.is_modal, pilot)
    close = app.screen.query_one("#close", Button)
    assert str(close.label) == "Close"
    assert await pilot.click(close)
    await wait_for(lambda: not app.screen.is_modal, pilot)
