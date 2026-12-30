"""Stored Parquet row group sizes, order and compression."""

from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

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
        [Decimal(lower), Decimal(upper), None, None], type=pa.decimal256(50, 2)
    )
    table = pa.table({"id": [0, 1, 2, 3], "amount": amounts, "label": ["x"] * 4})
    pq.write_table(table, path, row_group_size=3)
    first, last = groups_for(path)
    assert first.columns[1].statistics == ColumnStatistics(lower, upper, 1)
    assert last.columns[1].statistics == ColumnStatistics(None, None, 1)


@pytest.mark.parametrize("bound", ["min", "max"])
def test_single_wide_decimal_bound(tmp_path: Path, bound: str) -> None:
    path = tmp_path / "single-bound.parquet"
    amount = "-1234567891011213141512345678910112131415.00"
    amounts = pa.array([Decimal(amount)], type=pa.decimal256(50, 2))
    pq.write_table(pa.table({"amount": amounts}), path)

    # PyArrow writes both legacy and current bounds. Replace the compact Thrift
    # statistics with just null_count (field 3) and max_value (5) or min_value (6).
    # DECIMAL(50, 2) uses 21 big-endian bytes prefixed by the length 0x15.
    value = b"\x15" + int(amount.replace(".", "")).to_bytes(21, "big", signed=True)
    pair = b"\x18" + value + b"\x18" + value
    both = pair + b"\x16\x00\x28" + value + b"\x18" + value + b"\x11\x11"
    single = b"\x36\x00" + (b"\x38" if bound == "min" else b"\x28") + value
    data = path.read_bytes()
    start = len(data) - 8 - int.from_bytes(data[-8:-4], "little")
    footer = data[start:-8]
    assert footer.count(both) == 1
    footer = footer.replace(both, single)
    path.write_bytes(
        data[:start] + footer + len(footer).to_bytes(4, "little") + b"PAR1"
    )

    assert groups_for(path)[0].columns[0].statistics == ColumnStatistics(
        amount if bound == "min" else None, amount if bound == "max" else None, 0
    )


@pytest.mark.parametrize("timezone", [None, "UTC"])
def test_finite_timestamp_bounds_at_nanosecond_limits(
    tmp_path: Path, timezone: str | None
) -> None:
    path = tmp_path / "timestamp.parquet"
    limit = 2**63 - 1
    timestamps = pa.array([-limit, limit], type=pa.timestamp("ns", tz=timezone))
    pq.write_table(pa.table({"stamp": timestamps}), path)

    suffix = "+00" if timezone else ""
    assert groups_for(path)[0].columns[0].statistics == ColumnStatistics(
        f"1677-09-21 00:12:43.145224193{suffix}",
        f"2262-04-11 23:47:16.854775807{suffix}",
        0,
    )
