"""Shared test fixtures."""

from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest


@pytest.fixture
def iris_parquet() -> Path:
    """Return the bundled DuckDB-written file with known footer values."""
    return Path(__file__).resolve().parents[1] / "data" / "iris.parquet"


@pytest.fixture
def empty_parquet(tmp_path: Path) -> Path:
    """Three top-level fields, four leaves and no rows."""
    path = tmp_path / "empty.parquet"
    table = pa.table(
        {"id": [1], "profile": [{"name": "Ada", "active": True}], "note": ["text"]}
    )
    pq.write_table(table.slice(0, 0), path)
    return path


@pytest.fixture
def small_parquet(tmp_path: Path) -> Path:
    """Write a tiny well-formed parquet file and return its path.

    Generated in-line rather than read from `data/` so tests stay hermetic
    and independent of the source tree layout.
    """
    path = tmp_path / "smoke.parquet"
    table = pa.table(
        {
            "id": pa.array([1, 2, 3, 4, 5], type=pa.int64()),
            "name": ["alice", "bob", "carol", "dave", "eve"],
            "score": [1.5, 2.5, 3.5, 4.5, 5.5],
        }
    )
    pq.write_table(table, path)
    return path


@pytest.fixture
def grouped_parquet(tmp_path: Path) -> Path:
    """Six row groups with mixed compression and a shorter last group."""
    path = tmp_path / "groups.parquet"
    table = pa.table({"n": range(100), "name": [f"row-{i}" for i in range(100)]})
    pq.write_table(
        table, path, row_group_size=17, compression={"n": "snappy", "name": "gzip"}
    )
    return path
