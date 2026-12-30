"""DuckDB file metadata, ordered paging, budgets and cancellation."""

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Self
from unittest.mock import patch

import duckdb
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
import pytest

from parqx.data.metadata import read_metadata
from parqx.data.parquet import ParquetSource
from parqx.data.view import PageCache


def test_browsing_and_metadata_use_the_literal_source_path(tmp_path: Path) -> None:
    path = tmp_path / "sales[1].parquet"
    table = pa.table({"amount": [42, 73]})
    pq.write_table(table, path)
    pq.write_table(pa.table({"other": [9]}), tmp_path / "sales1.parquet")

    source = ParquetSource(
        path, page_rows=10, page_bytes=1024, memory_limit="64MB", threads=1
    )
    assert source.row_count == source.read_metadata().num_rows == 2
    assert source.schema.names == ["amount"]
    assert source.read_window(0, 2).table.equals(table)


def test_metadata_and_ordered_cross_group_windows(tmp_path: Path) -> None:
    path = tmp_path / "groups.parquet"
    table = pa.table({"n": range(100), "name": [f"row-{i}" for i in range(100)]})
    pq.write_table(table, path, row_group_size=17)
    with patch("pyarrow.parquet.ParquetFile", side_effect=AssertionError("Arrow read")):
        source = ParquetSource(
            path,
            page_rows=4096,
            page_bytes=4 * 1024 * 1024,
            memory_limit="256MB",
            threads=2,
        )
        assert source.row_count == 100
        for start, stop in [(-2, 2), (15, 22), (51, 80), (99, 101), (100, 100)]:
            page = source.read_window(start, stop)
            assert page.start == max(start, 0)
            assert page.table.schema.equals(source.schema)
            assert page.table.equals(
                table.slice(max(start, 0), min(stop, 100) - max(start, 0))
            )


def test_metadata_does_not_decode_column_data(tmp_path: Path) -> None:
    path = tmp_path / "corrupt-page.parquet"
    pq.write_table(
        pa.table({"n": range(1000)}), path, compression="NONE", use_dictionary=False
    )
    with duckdb.connect() as connection:
        metadata = connection.execute(
            "SELECT data_page_offset FROM parquet_metadata(?)", [str(path)]
        ).fetchone()
    assert metadata is not None
    with path.open("r+b") as file:
        file.seek(int(metadata[0]))
        file.write(b"\xff" * 32)
    overview = read_metadata(path, memory_limit="64MB", threads=1)
    assert overview.num_rows == 1000
    assert overview.num_columns == 1
    source = ParquetSource(
        path,
        page_rows=4096,
        page_bytes=4 * 1024 * 1024,
        memory_limit="256MB",
        threads=2,
    )
    assert source.row_count == 1000
    assert source.schema.names == ["n"]
    with pytest.raises(duckdb.Error):
        source.read_window(0, 256)


def test_page_row_limit_is_independent_of_requested_window(tmp_path: Path) -> None:
    path = tmp_path / "prefetch.parquet"
    table = pa.table({"n": range(8192)})
    pq.write_table(table, path)
    source = ParquetSource(
        path,
        page_rows=4096,
        page_bytes=4 * 1024 * 1024,
        memory_limit="256MB",
        threads=2,
    )
    page = source.read_window(0, 8192)
    assert page.table.equals(table.slice(0, 4096))
    assert (
        ParquetSource(
            path,
            page_rows=4,
            page_bytes=4 * 1024 * 1024,
            memory_limit="256MB",
            threads=2,
        )
        .read_window(35, 80)
        .stop
        == 39
    )


def test_empty_request_creates_no_resources(small_parquet: Path) -> None:
    source = ParquetSource(
        small_parquet,
        page_rows=4096,
        page_bytes=4 * 1024 * 1024,
        memory_limit="256MB",
        threads=2,
    )
    with (
        patch.object(Path, "stat", side_effect=AssertionError("stat")),
        patch("parqx.data.duckdb.duckdb.connect", side_effect=AssertionError("open")),
    ):
        page = source.read_window(3, 2)
        assert page.start == page.stop == 3
        assert page.table.schema.equals(source.schema)


def test_source_file_changes_are_rejected(small_parquet: Path) -> None:
    source = ParquetSource(
        small_parquet,
        page_rows=4096,
        page_bytes=4 * 1024 * 1024,
        memory_limit="256MB",
        threads=2,
    )
    small_parquet.write_bytes(b"changed")
    with pytest.raises(OSError, match=r"source file changed.*Reopen"):
        source.read_window(0, 5)


def test_source_change_during_failed_inspection_requires_reopening(
    small_parquet: Path,
) -> None:
    source = ParquetSource(
        small_parquet,
        page_rows=4096,
        page_bytes=4 * 1024 * 1024,
        memory_limit="256MB",
        threads=2,
    )

    def change_and_fail(*_args: object) -> None:
        small_parquet.write_bytes(b"changed")
        raise duckdb.IOException("invalid footer")

    with (
        patch.object(duckdb.DuckDBPyConnection, "execute", side_effect=change_and_fail),
        pytest.raises(OSError, match=r"source file changed.*Reopen"),
    ):
        source.read_metadata()


def test_window_byte_budget_applies_across_batches(tmp_path: Path) -> None:
    path = tmp_path / "wide.parquet"
    table = pa.table({"text": ["x" * 100] * 500})
    pq.write_table(table, path)
    budget = table.slice(0, 300).nbytes
    source = ParquetSource(
        path, page_bytes=budget, page_rows=4096, memory_limit="256MB", threads=2
    )
    page = source.read_window(0, 4096)
    assert 256 < page.stop < 500
    assert page.table.equals(table.slice(0, page.stop))
    assert page.table.nbytes <= budget
    assert source.read_window(page.stop, 4096).table.equals(table.slice(page.stop))


def test_single_oversized_value_can_be_read(tmp_path: Path) -> None:
    path = tmp_path / "oversized.parquet"
    value = "x" * 1000
    pq.write_table(pa.table({"text": [value, "small"]}), path)
    source = ParquetSource(
        path, page_bytes=16, page_rows=4096, memory_limit="256MB", threads=2
    )
    page = source.read_window(0, 2)
    assert page.table.num_rows == 1
    assert page.table.column(0)[0].as_py() == value
    assert source.read_window(1, 2).table.column(0)[0].as_py() == "small"


def test_window_does_not_retain_discarded_buffers(tmp_path: Path) -> None:
    path = tmp_path / "buffers.parquet"
    pq.write_table(pa.table({"text": ["small", "x" * 8192]}), path)
    source = ParquetSource(
        path, page_bytes=16, page_rows=4096, memory_limit="256MB", threads=2
    )
    page = source.read_window(0, 2)
    assert page.table.num_rows == 1
    assert page.table.column(0)[0].as_py() == "small"
    assert page.table.get_total_buffer_size() < 1024
    cache = PageCache(source.schema, source.row_count, cache_bytes=32 * 1024 * 1024)
    cache.add_page(page)
    assert cache.cache_bytes <= 16


def test_empty_file_keeps_schema(tmp_path: Path) -> None:
    path = tmp_path / "empty.parquet"
    pq.write_table(pa.table({"x": pa.array([], type=pa.int64())}), path)
    source = ParquetSource(
        path,
        page_rows=4096,
        page_bytes=4 * 1024 * 1024,
        memory_limit="256MB",
        threads=2,
    )
    assert source.row_count == 0
    page = source.read_window(0, 10)
    assert page.table.column_names == ["x"]
    assert page.start == page.stop == 0


def test_file_row_number_and_partition_named_directories_are_plain_data(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "year=2026"
    directory.mkdir()
    path = directory / "names.parquet"
    table = pa.table({"file_row_number": [900, 100, 500], "year": [1, 2, 3]})
    pq.write_table(table, path, row_group_size=1)
    source = ParquetSource(
        path,
        page_rows=4096,
        page_bytes=4 * 1024 * 1024,
        memory_limit="256MB",
        threads=2,
    )
    assert source.schema.names == table.schema.names
    assert source.read_window(1, 3).table.equals(table.slice(1))


def test_metadata_and_pages_share_duckdb_type_semantics(tmp_path: Path) -> None:
    path = tmp_path / "types.parquet"
    pq.write_table(
        pa.table(
            {
                "time": pa.array([123456789], type=pa.timestamp("ns", tz="UTC")),
                "category": pa.DictionaryArray.from_arrays(
                    pa.array([0], type=pa.int8()), pa.array(["shown"])
                ),
                "A": [1],
                "a": [2],
            }
        ),
        path,
    )
    source = ParquetSource(
        path,
        page_rows=4096,
        page_bytes=4 * 1024 * 1024,
        memory_limit="256MB",
        threads=2,
    )
    page = source.read_window(0, 1)
    assert page.table.schema.equals(source.schema)
    assert source.schema.names == ["time", "category", "A", "a_1"]
    assert source.schema.field("category").type == pa.string()
    timestamp = pc.cast(page.table.column("time")[0], pa.timestamp("ns", tz="UTC"))
    assert timestamp == pa.scalar(123456789, type=pa.timestamp("ns", tz="UTC"))
    assert page.table.column("category")[0].as_py() == "shown"


@pytest.mark.parametrize("precision", [39, 50, 76])
@pytest.mark.parametrize("nested", [False, True])
def test_unsupported_decimal_precision_is_rejected_before_reading_values(
    tmp_path: Path, precision: int, nested: bool
) -> None:
    path = tmp_path / "decimal.parquet"
    decimal_type = pa.decimal256(precision, 2)
    data_type = (
        pa.struct([pa.field("amount", decimal_type)]) if nested else decimal_type
    )
    value = {"amount": Decimal("123456.78")} if nested else Decimal("123456.78")
    pq.write_table(pa.table({"value": pa.array([value], type=data_type)}), path)
    with pytest.raises(ValueError, match=r"decimal precision .*at most 38"):
        ParquetSource(
            path,
            page_rows=4096,
            page_bytes=4 * 1024 * 1024,
            memory_limit="256MB",
            threads=2,
        )


def test_supported_decimal_precision_preserves_values(tmp_path: Path) -> None:
    path = tmp_path / "decimal38.parquet"
    value = Decimal("123456789012345678901234567890123456.78")
    pq.write_table(
        pa.table({"amount": pa.array([value], type=pa.decimal256(38, 2))}), path
    )
    source = ParquetSource(
        path,
        page_rows=4096,
        page_bytes=4 * 1024 * 1024,
        memory_limit="256MB",
        threads=2,
    )
    assert source.read_window(0, 1).table.column(0)[0].as_py() == value


def test_failed_read_closes_reader_before_connection(small_parquet: Path) -> None:
    source = ParquetSource(
        small_parquet,
        page_rows=4096,
        page_bytes=4 * 1024 * 1024,
        memory_limit="256MB",
        threads=2,
    )
    closed: list[str] = []
    original_exit = duckdb.DuckDBPyConnection.__exit__

    def exit_connection(
        connection: duckdb.DuckDBPyConnection, typ: object, exc: object, tb: object
    ) -> None:
        try:
            original_exit(connection, typ, exc, tb)
        finally:
            closed.append("connection")

    class Reader:
        schema = source.schema

        def __enter__(self) -> Self:
            return self

        def __iter__(self) -> Iterator[pa.RecordBatch]:
            raise RuntimeError("read failed")

        def __exit__(self, typ: object, exc: object, tb: object) -> None:
            closed.append("reader")

    with (
        patch.object(duckdb.DuckDBPyConnection, "__exit__", exit_connection),
        patch.object(duckdb.DuckDBPyRelation, "to_arrow_reader", return_value=Reader()),
        pytest.raises(RuntimeError, match="read failed"),
    ):
        source.read_window(0, 1)
    assert closed.index("reader") < closed.index("connection")
    assert closed.count("reader") == closed.count("connection") == 1
