"""Stored Parquet file information, independent of row browsing."""

import os
from pathlib import Path

import pytest

from parqx.data.metadata import read_metadata


def test_iris_overview(iris_parquet: Path) -> None:
    overview = read_metadata(iris_parquet, memory_limit="64MB", threads=1)
    assert overview.file_size_bytes == 2446
    assert overview.num_rows == 150
    assert overview.num_columns == 5
    assert overview.num_row_groups == 1
    assert overview.created_by == "DuckDB"


def test_empty_file_counts_only_top_level_fields(empty_parquet: Path) -> None:
    overview = read_metadata(empty_parquet, memory_limit="64MB", threads=1)
    assert overview.num_rows == 0
    assert overview.num_columns == 3


def test_size_and_footer_belong_to_the_same_file(
    iris_parquet: Path, small_parquet: Path
) -> None:
    requested = small_parquet.rename(small_parquet.with_name("sample[1].parquet"))
    requested.with_name("sample1.parquet").write_bytes(iris_parquet.read_bytes())
    overview = read_metadata(requested, memory_limit="64MB", threads=1)
    assert overview.file_size_bytes == requested.stat().st_size
    assert overview.num_rows == 5
    assert overview.num_columns == 3


@pytest.mark.skipif(os.name == "nt", reason="Backslash is a Windows path separator")
def test_backslash_in_filename_is_literal_even_with_a_matching_directory(
    iris_parquet: Path, small_parquet: Path
) -> None:
    requested = small_parquet.rename(small_parquet.with_name(r"a\[b].parquet"))
    other = requested.parent / "a" / "[b].parquet"
    other.parent.mkdir()
    other.write_bytes(iris_parquet.read_bytes())
    overview = read_metadata(requested, memory_limit="64MB", threads=1)
    assert overview.file_size_bytes == requested.stat().st_size
    assert overview.num_rows == 5
    assert overview.num_columns == 3
