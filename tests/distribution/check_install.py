"""Smoke test for a built parqx distribution.

Run against an installed wheel or sdist (NOT the source tree) to catch
packaging-time regressions that the pytest suite cannot see: a missing
submodule, a broken `[project.scripts]` entry point, an unshipped
`py.typed` marker, or a runtime dependency that was only available in dev.

Invoked from the CI and release workflows:

    uv run --isolated --no-project --with dist/*.whl tests/distribution/check_install.py
    uv run --isolated --no-project --with dist/*.tar.gz tests/distribution/check_install.py

The `--isolated --no-project` flags mean the only things available are the
standard library, the built parqx artifact, and parqx's declared runtime
dependencies. Do not import pytest or any other dev-only package here.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tomllib
from importlib import metadata, resources
from pathlib import Path
from tempfile import TemporaryDirectory

import orjson
import pyarrow as pa
import pyarrow.parquet as pq

from parqx.catalog import SourceCatalog
from parqx.config import ParqxConfig
from parqx.data.parquet import ParquetSource
from parqx.query import execute_query

EXPECTED_MODULES: tuple[str, ...] = (
    "parqx",
    "parqx.catalog",
    "parqx.cli",
    "parqx.config",
    "parqx.data",
    "parqx.data.duckdb",
    "parqx.data.key_value",
    "parqx.data.metadata",
    "parqx.data.parquet",
    "parqx.data.row_groups",
    "parqx.data.schema",
    "parqx.data.view",
    "parqx.logger",
    "parqx.metadata_json",
    "parqx.metadata_report",
    "parqx.query",
    "parqx.tui.app",
    "parqx.tui.cell_formatter",
    "parqx.tui.query",
    "parqx.tui.query.confirm_close",
    "parqx.tui.query.delivery",
    "parqx.tui.query.workspace",
    "parqx.tui.sources",
    "parqx.tui.sources.metadata",
    "parqx.tui.sources.metadata_list",
    "parqx.tui.sources.pane",
    "parqx.tui.sources.read_schedule",
    "parqx.tui.sources.tree",
    "parqx.tui.table",
    "parqx.tui.table.arrow_table",
    "parqx.tui.table.column_layout",
    "parqx.tui.table.view",
    "parqx.tui.values",
    "parqx.tui.values.browser",
    "parqx.tui.values.children",
    "parqx.tui.values.document",
    "parqx.tui.values.node",
    "parqx.tui.values.reader",
    "parqx.tui.values.scalar",
)


def check_imports() -> None:
    """Every public submodule should import without error."""
    for name in EXPECTED_MODULES:
        __import__(name)
    print(f"OK: imported {len(EXPECTED_MODULES)} modules")


def check_version_metadata() -> None:
    """Installed metadata should match the release being built."""
    project_file = Path(__file__).resolve().parents[2] / "pyproject.toml"
    expected = tomllib.loads(project_file.read_text(encoding="utf-8"))["project"][
        "version"
    ]
    version = metadata.version("parqx")
    assert version == expected, f"installed {version!r}, expected {expected!r}"
    print(f"OK: parqx version metadata = {version!r}")


def check_py_typed_marker() -> None:
    """The `py.typed` marker must be bundled inside the installed package.

    It lives at `src/parqx/py.typed` in the source tree, but only ends up in
    the wheel if the build backend actually picks it up. Easy to silently lose.
    """
    marker = resources.files("parqx") / "py.typed"
    assert marker.is_file(), f"missing py.typed marker: {marker}"
    print("OK: py.typed marker is bundled")


def check_cli_entry_points() -> None:
    """Exercise the installed console script and module outside the source tree."""
    sample = Path(__file__).resolve().parents[2] / "data" / "iris.parquet"
    with TemporaryDirectory(prefix="parqx-cli-smoke-") as directory:
        shutil.copyfile(sample, Path(directory) / sample.name)
        env = {
            **os.environ,
            "HOME": directory,
            "USERPROFILE": directory,
            "COLUMNS": "100",
            "TERM": "dumb",
            "PYTHONIOENCODING": "utf-8",
        }

        def run(*command: str) -> str:
            result = subprocess.run(
                command,
                cwd=directory,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                encoding="utf-8",
                check=True,
                timeout=30,
            )
            assert result.stderr == "", (command, result.stderr)
            return result.stdout.strip()

        for entry in (["parqx"], [sys.executable, "-m", "parqx"]):
            assert run(*entry, "--version") == f"parqx {metadata.version('parqx')}"
            help_text = run(*entry, "--help")
            assert "metadata" in help_text.partition("Commands")[2], help_text
            assert "--full" in run(*entry, "metadata", "--help")
            report = run(*entry, "metadata", sample.name)
            for expected in (
                sample.name,
                "Overview",
                "DuckDB",
                "150",
                "Schema",
                "sepal.length",
                "Row Groups",
                "SNAPPY",
                "No key-value metadata.",
            ):
                assert expected in report, report
            output = run(*entry, "metadata", "-o", "json", sample.name)
            assert output == run(
                *entry, "metadata", "--full", "--output", "json", sample.name
            )
            (iris,) = orjson.loads(output)
            assert iris["file"] == sample.name
            assert iris["num_rows"] == 150
            (group,) = iris["row_groups"]
            assert group["compressed_size_bytes"] == 1885
            assert group["compression"] == "SNAPPY"
            assert group["columns"][0]["path"] == ["sepal.length"]
            assert group["columns"][-1]["statistics"] == {
                "min": "Setosa",
                "max": "Virginica",
                "null_count": 0,
            }
    print(
        "OK: both CLI entry points display help, version and Iris table and JSON reports"
    )


def check_parquet_browsing() -> None:
    """Read bounded windows through the installed DuckDB-backed source."""
    with TemporaryDirectory(prefix="parqx-browse-smoke-") as temporary:
        directory = Path(temporary) / "year=2026"
        directory.mkdir()
        path = directory / "browse.parquet"
        table = pa.table(
            {"id": range(6_000), "label": [f"row-{index}" for index in range(6_000)]}
        )
        pq.write_table(table, path, row_group_size=1_000)

        source = ParquetSource(
            path,
            page_rows=4096,
            page_bytes=4 * 1024 * 1024,
            memory_limit="256MB",
            threads=2,
        )
        assert source.row_count == table.num_rows
        assert source.schema.names == table.column_names
        first = source.read_window(0, table.num_rows)
        assert first.start == 0
        assert first.table.num_rows == 4_096
        assert first.table.nbytes <= 4 * 1024 * 1024
        assert first.table.equals(table.slice(0, 4_096))
        later = source.read_window(4_200, 4_300)
        assert later.start == 4_200
        assert later.table.equals(table.slice(4_200, 100))
    print("OK: DuckDB browsing preserves row order and bounded windows")


def check_multi_source_query() -> None:
    """Exercise installed Arrow and DuckDB integration with two complete files."""
    with TemporaryDirectory(prefix="parqx-smoke-") as temporary:
        users = Path(temporary) / "users.parquet"
        orders = Path(temporary) / "orders.parquet"
        pq.write_table(pa.table({"id": [1, 2]}), users)
        pq.write_table(pa.table({"user_id": [1, 1, 2], "amount": [10, 15, 7]}), orders)
        catalog = SourceCatalog([users, orders, users])
        assert len(catalog.entries) == 2
        for entry in catalog.entries:
            catalog.mark_ready(entry.spec.source_id)
        result = execute_query(
            catalog.snapshot(),
            'SELECT count(*), sum(o.amount) FROM "users" u JOIN "orders" o ON u.id = o.user_id',
            config=ParqxConfig(preview_rows=1),
        )
        assert result.table.column(0)[0].as_py() == 3
        assert result.table.column(1)[0].as_py() == 32
        assert result.truncation_reason is None
    print("OK: multi-source JOIN reads complete inputs with a bounded preview")


def main() -> None:
    check_imports()
    check_version_metadata()
    check_py_typed_marker()
    check_cli_entry_points()
    check_parquet_browsing()
    check_multi_source_query()
    print("All smoke checks passed.")


if __name__ == "__main__":
    main()
