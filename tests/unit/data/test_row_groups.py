"""Stored Parquet row group sizes, order and compression."""

from glob import escape as escape_glob
from pathlib import Path

from parqx.data.duckdb import connect
from parqx.data.row_groups import RowGroup, read_row_groups


def groups_for(path: Path) -> tuple[RowGroup, ...]:
    with connect(memory_limit="64MB", threads=2) as connection:
        return read_row_groups(connection, escape_glob(str(path)))


def test_iris_row_group(iris_parquet: Path) -> None:
    assert groups_for(iris_parquet) == (RowGroup(0, 150, 1885, "SNAPPY"),)


def test_mixed_row_groups_in_file_order(grouped_parquet: Path) -> None:
    groups = groups_for(grouped_parquet)
    assert [group.id for group in groups] == list(range(6))
    assert [group.num_rows for group in groups] == [17, 17, 17, 17, 17, 15]
    assert all(group.compression == "Mixed" for group in groups)


def test_empty_row_group_is_preserved(empty_parquet: Path) -> None:
    groups = groups_for(empty_parquet)
    assert [(group.id, group.num_rows) for group in groups] == [(0, 0)]
