"""Stored Parquet row group sizes, order and compression."""

from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from parqx.data.metadata import read_metadata
from parqx.data.row_groups import ColumnStatistics, RowGroup


def groups_for(path: Path) -> tuple[RowGroup, ...]:
    return read_metadata(path, memory_limit="64MB", threads=2).row_groups


def test_iris_row_group(iris_parquet: Path) -> None:
    (group,) = groups_for(iris_parquet)
    assert (
        group.id,
        group.num_rows,
        group.compressed_size_bytes,
        group.compression,
    ) == (0, 150, 1885, "SNAPPY")
    first, last = group.columns[0], group.columns[-1]
    assert first.path == ("sepal.length",)
    assert first.statistics == ColumnStatistics("4.3", "7.9", 0)
    assert last.path == ("variety",)
    assert last.statistics == ColumnStatistics("Setosa", "Virginica", 0)


def test_mixed_row_groups_in_file_order(grouped_parquet: Path) -> None:
    groups = groups_for(grouped_parquet)
    assert [group.id for group in groups] == list(range(6))
    assert [group.num_rows for group in groups] == [17, 17, 17, 17, 17, 15]
    assert all(group.compression == "Mixed" for group in groups)
    n, name = groups[5].columns
    assert n.compression == "SNAPPY"
    assert n.statistics == ColumnStatistics("85", "99", 0)
    assert name.compression == "GZIP"
    assert name.statistics == ColumnStatistics("row-85", "row-99", 0)


def test_empty_row_group_is_preserved(empty_parquet: Path) -> None:
    groups = groups_for(empty_parquet)
    assert [(group.id, group.num_rows) for group in groups] == [(0, 0)]


def test_missing_statistics_precision_and_leaf_paths(statistics_parquet: Path) -> None:
    columns = groups_for(statistics_parquet)[0].columns
    assert columns[0].statistics == ColumnStatistics(None, None, 0)
    assert columns[1].statistics == ColumnStatistics(None, None, None)
    assert columns[2].statistics == ColumnStatistics("12.00", "12.00", 0)
    assert columns[3].statistics.min == "03:25:45.123456789"
    assert columns[4].statistics.max == "1970-01-01 03:25:45.123456789"
    assert columns[5].path == ("sepal.length",)
    assert columns[5].statistics.min == "1"
    assert columns[6].path == ("sepal", "length")
    assert columns[6].statistics.min == "2"


def test_decimal_bounds_beyond_duckdb_precision(tmp_path: Path) -> None:
    path = tmp_path / "wide[1].parquet"
    lower = "1234567891011213141512345678910112131415.00"
    upper = "1234567891011213141512345678910112131415.01"
    amounts = pa.array(
        [Decimal(lower), Decimal(upper), None], type=pa.decimal256(50, 2)
    )
    pq.write_table(pa.table({"amount": amounts}), path)
    column = groups_for(path)[0].columns[0]
    assert column.statistics == ColumnStatistics(lower, upper, 1)
