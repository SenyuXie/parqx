"""Stored Parquet file information, independent of row browsing."""

from pathlib import Path

from parqx.data.metadata import read_overview


def test_iris_overview(iris_parquet: Path) -> None:
    overview = read_overview(iris_parquet, memory_limit="64MB", threads=1)
    assert overview.file_size_bytes == 2446
    assert overview.num_rows == 150
    assert overview.num_columns == 5
    assert overview.num_row_groups == 1
    assert overview.created_by == "DuckDB"


def test_empty_file_counts_only_top_level_fields(empty_parquet: Path) -> None:
    overview = read_overview(empty_parquet, memory_limit="64MB", threads=1)
    assert overview.num_rows == 0
    assert overview.num_columns == 3


def test_size_and_footer_belong_to_the_same_file(
    iris_parquet: Path, small_parquet: Path
) -> None:
    requested = small_parquet.rename(small_parquet.with_name("sample[1].parquet"))
    requested.with_name("sample1.parquet").write_bytes(iris_parquet.read_bytes())
    overview = read_overview(requested, memory_limit="64MB", threads=1)
    assert overview.file_size_bytes == requested.stat().st_size
    assert overview.num_rows == 5
    assert overview.num_columns == 3
