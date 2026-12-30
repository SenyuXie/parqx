"""Stored row groups and per-chunk statistics from the Parquet footer."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import chain, groupby
from operator import itemgetter
from pathlib import Path

import duckdb

from parqx.data._footer import Bounds, raw_bounds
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


def _decimal(raw: bytes | None, scale: int) -> str | None:
    if raw is None:
        return None
    # Construct with the exponent directly to avoid rounding to the decimal context.
    unscaled = int.from_bytes(raw, "big", signed=True)
    return format(Decimal(f"{unscaled}e-{scale}"), "f")


def _timestamp(value: str | None, raw: bytes | None, logical: str) -> str | None:
    if raw is None or value not in ("-infinity", "infinity"):
        return value
    # DuckDB reserves two finite int64 timestamps as infinity sentinels.
    ticks = int.from_bytes(raw, "little", signed=True)
    if not logical.startswith("TIMESTAMP(NANOS"):
        # The millisecond and microsecond extremes exceed datetime's year range.
        return str(ticks)
    seconds, nanos = divmod(ticks, 1_000_000_000)
    stamp = datetime(1970, 1, 1) + timedelta(seconds=seconds)
    suffix = "+00" if "isAdjustedToUTC=true" in logical else ""
    return f"{stamp:%Y-%m-%d %H:%M:%S}.{nanos:09}{suffix}"


def read_row_groups(
    connection: duckdb.DuckDBPyConnection,
    literal_path: str,
    schema: tuple[SchemaNode, ...],
) -> tuple[RowGroup, ...]:
    """Pair chunks with the original schema by leaf ordinal, never by splitting names."""
    leaves = [
        (node.path, node.physical_type, node.logical_type, node.wide_decimal_scale)
        for node in schema
        if node.physical_type is not None
    ]
    numeric = {
        i
        for i, (_, _, logical, scale) in enumerate(leaves)
        if scale is not None or (logical and logical.startswith("TIMESTAMP"))
    }
    result = connection.execute(
        """
        SELECT row_group_id, row_group_num_rows, column_id, total_compressed_size,
               compression, coalesce(stats_min_value, stats_min),
               coalesce(stats_max_value, stats_max), stats_null_count, file_name
        FROM parquet_metadata(?)
        ORDER BY row_group_id, column_id
        """,
        [literal_path],
    )
    groups: list[RowGroup] = []
    bounds: dict[tuple[int, int], Bounds] | None = None
    chunks = chain.from_iterable(iter(lambda: result.fetchmany(1024), []))
    for (group_id, count), rows in groupby(chunks, key=itemgetter(0, 1)):
        columns: list[ColumnChunk] = []
        size = 0
        for leaf, row in zip(leaves, rows, strict=True):
            names, physical, logical, scale = leaf
            _, _, index, compressed, codec, lower, upper, nulls, file_name = row
            if index != len(columns):
                raise ValueError("Column chunk does not match the Parquet schema")
            # Only revisit the footer for values DuckDB cannot represent exactly.
            if index in numeric and (
                scale is not None
                or lower in ("infinity", "-infinity")
                or upper in ("infinity", "-infinity")
            ):
                if bounds is None:
                    bounds = raw_bounds(Path(file_name), numeric)
                if (group_id, index) not in bounds:
                    raise ValueError("Inconsistent Parquet column statistics")
                raw_min, raw_max = bounds[group_id, index]
                if scale is not None:
                    lower = _decimal(raw_min, scale)
                    upper = _decimal(raw_max, scale)
                elif logical:
                    lower = _timestamp(lower, raw_min, logical)
                    upper = _timestamp(upper, raw_max, logical)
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
