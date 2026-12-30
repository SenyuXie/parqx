"""Shared test fixtures."""

from decimal import Decimal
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


@pytest.fixture
def entries_parquet(tmp_path: Path) -> Path:
    """File-level entries with duplicate keys, missing, binary and long values."""
    path = tmp_path / "entries.parquet"
    entries: list[tuple[str | bytes, str | bytes]] = [
        ("tag", "first"),
        ("tag", "second"),
        ("empty", ""),
        ("missing", ""),
        ("00ff", "00ff"),
        (b"\x00\xff", b"\x00\xff"),
        ("json", '{"count": 2}'),
        *(("part", str(i)) for i in range(20)),
        ("notes", "[bold]你好[/bold]\n\x1b[31m" + "Ω" * 2500 + "\nEND OF NOTES"),
    ]
    pq.write_table(pa.table({"id": [1]}, metadata=entries), path)

    # PyArrow always writes a value. Remove the empty binary field (0x18 0x00)
    # from just the "missing" entry, then update the Parquet footer length.
    data = path.read_bytes()
    start = len(data) - 8 - int.from_bytes(data[-8:-4], "little")
    footer = data[start:-8].replace(b"missing\x18\x00", b"missing", 1)
    path.write_bytes(
        data[:start] + footer + len(footer).to_bytes(4, "little") + b"PAR1"
    )
    return path


@pytest.fixture
def statistics_parquet(tmp_path: Path) -> Path:
    """Stored precision, dotted and nested names, and two forms of missing statistics."""
    path = tmp_path / "statistics.parquet"
    table = pa.table(
        {
            "unbounded": [float("nan")],
            "omitted": [3],
            "amount": pa.array([Decimal("12.00")], type=pa.decimal128(9, 2)),
            "clock": pa.array([12_345_123_456_789], type=pa.time64("ns")),
            "instant": pa.array([12_345_123_456_789], type=pa.timestamp("ns")),
            "sepal.length": [1],
            "sepal": [{"length": 2}],
        }
    )
    pq.write_table(
        table,
        path,
        write_statistics=["unbounded", "amount", "clock", "instant", "sepal.length"],
    )
    return path
