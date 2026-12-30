"""Stored row groups and per-chunk statistics from the Parquet footer."""

import re
from dataclasses import dataclass
from decimal import Decimal
from glob import escape as escape_glob
from itertools import chain, groupby
from operator import itemgetter
from pathlib import Path

import duckdb
import pyarrow.parquet as pq

from parqx.data.schema import SchemaNode


@dataclass(frozen=True, slots=True)
class ColumnStatistics:
    """Independently optional bounds and null count recorded by the writer."""

    min: str | None
    max: str | None
    null_count: int | None


@dataclass(frozen=True, slots=True)
class ColumnChunk:
    """One stored leaf column within a specific row group."""

    path: tuple[str, ...]
    physical_type: str
    logical_type: str | None
    compression: str
    statistics: ColumnStatistics


@dataclass(frozen=True, slots=True)
class RowGroup:
    """One row group's compressed storage and ordered column chunks."""

    id: int
    num_rows: int
    compressed_size_bytes: int
    compression: str
    columns: tuple[ColumnChunk, ...]


def _wide_decimal(logical: str | None) -> bool:
    match = re.match(r"DECIMAL\((\d+),", logical or "")
    return match is not None and int(match[1]) > 38


def read_row_groups(
    connection: duckdb.DuckDBPyConnection, path: Path, schema: tuple[SchemaNode, ...]
) -> tuple[RowGroup, ...]:
    """Pair chunks with the original schema by leaf ordinal, never by splitting names."""
    leaves = [
        (
            node.path,
            node.physical_type,
            node.logical_type,
            _wide_decimal(node.logical_type),
        )
        for node in schema
        if node.physical_type is not None
    ]
    result = connection.execute(
        """
        SELECT row_group_id, row_group_num_rows, column_id, total_compressed_size,
               compression, coalesce(stats_min_value, stats_min),
               coalesce(stats_max_value, stats_max), stats_null_count
        FROM parquet_metadata(?)
        ORDER BY row_group_id, column_id
        """,
        [escape_glob(str(path))],
    )
    groups: list[RowGroup] = []
    footer: pq.FileMetaData | None = None
    chunks = chain.from_iterable(iter(lambda: result.fetchmany(1024), []))
    for (group_id, count), rows in groupby(chunks, key=itemgetter(0, 1)):
        columns: list[ColumnChunk] = []
        size = 0
        for leaf, row in zip(leaves, rows, strict=True):
            names, physical, logical, wide_decimal = leaf
            _, _, index, compressed, codec, lower, upper, nulls = row
            if index != len(columns):
                raise ValueError("Column chunk does not match the Parquet schema")
            # DuckDB converts wider decimals to a lossy double. Decode only those
            # bounds from the same footer, without reading column data.
            if wide_decimal and (lower is not None or upper is not None):
                if footer is None:
                    footer = pq.read_metadata(path)
                stats = footer.row_group(group_id).column(index).statistics
                if stats is not None:
                    if lower is not None and isinstance(stats.min, Decimal):
                        lower = format(stats.min, "f")
                    if upper is not None and isinstance(stats.max, Decimal):
                        upper = format(stats.max, "f")
            size += compressed
            columns.append(
                ColumnChunk(
                    names,
                    physical,
                    logical,
                    codec,
                    ColumnStatistics(lower, upper, nulls),
                )
            )
        codecs = {column.compression for column in columns}
        groups.append(
            RowGroup(
                group_id,
                count,
                size,
                codecs.pop() if len(codecs) == 1 else "Mixed",
                tuple(columns),
            )
        )
    return tuple(groups)
