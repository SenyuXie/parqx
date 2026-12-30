"""Stored row groups and per-chunk statistics from the Parquet footer."""

from collections.abc import Iterable, Iterator, Set
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import chain, groupby
from operator import itemgetter
from pathlib import Path
from struct import pack

import duckdb

from parqx.data._footer import Bounds, raw_bounds, without_timestamp_bounds
from parqx.data.duckdb import literal_path
from parqx.data.schema import SchemaNode, TemporalType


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


_FLOAT_FORMATS = {"FLOAT": "<f", "DOUBLE": "<d", "FLOAT16": "<e"}


def _float_bound(value: str | None, raw: bytes | None, fmt: str) -> str | None:
    # DuckDB omits infinities. Do not promote absent or NaN bounds to values.
    if value is None and raw is not None:
        if raw == pack(fmt, float("-inf")):
            return "-Infinity"
        if raw == pack(fmt, float("inf")):
            return "+Infinity"
    return value


def _temporal_bound(raw: bytes | None, temporal: TemporalType) -> str | None:
    if raw is None:
        return None
    ticks = int.from_bytes(raw, "little", signed=True)
    # Parquet has no infinity sentinels. Outside the calendar range, preserve
    # the signed integer in the unit recorded in the schema.
    epoch = datetime(1970, 1, 1)
    try:
        if temporal.kind == "DATE":
            return (epoch + timedelta(days=ticks)).date().isoformat()
        digits = {"MILLIS": 3, "MICROS": 6, "NANOS": 9}[temporal.unit]
        seconds, fraction = divmod(ticks, 10**digits)
        stamp = epoch + timedelta(seconds=seconds)
    except OverflowError:
        return str(ticks)
    text = stamp.isoformat(" ")
    if fraction:
        text += f".{fraction:0{digits}}".rstrip("0")
    if temporal.adjusted_to_utc:
        text += "+00"
    return text


type _ChunkRow = tuple[int, int, int, int, str, str | None, str | None, int | None]


def _duckdb_chunks(
    connection: duckdb.DuckDBPyConnection, path: Path
) -> Iterator[_ChunkRow]:
    result = connection.execute(
        """
        SELECT row_group_id, row_group_num_rows, column_id, total_compressed_size,
               compression, coalesce(stats_min_value, stats_min),
               coalesce(stats_max_value, stats_max), stats_null_count
        FROM parquet_metadata(?)
        ORDER BY row_group_id, column_id
        """,
        [literal_path(path)],
    )
    return chain.from_iterable(iter(lambda: result.fetchmany(1024), []))


def _groups(
    path: Path,
    leaves: tuple[SchemaNode, ...],
    chunks: Iterable[_ChunkRow],
    *,
    raw_timestamps: Set[int] = frozenset(),
) -> tuple[RowGroup, ...]:
    floats = {
        i: _FLOAT_FORMATS[kind]
        for i, node in enumerate(leaves)
        if (kind := node.logical_type or node.physical_type or "") in _FLOAT_FORMATS
    }
    numeric = set(floats) | {
        i
        for i, node in enumerate(leaves)
        if node.wide_decimal_scale is not None
        or (node.temporal and node.temporal.kind in ("DATE", "TIMESTAMP"))
    }
    groups: list[RowGroup] = []
    bounds: dict[tuple[int, int], Bounds] | None = None
    for (group_id, count), rows in groupby(chunks, key=itemgetter(0, 1)):
        columns: list[ColumnChunk] = []
        size = 0
        for node, row in zip(leaves, rows, strict=True):
            _, _, index, compressed, codec, lower, upper, nulls = row
            if index != len(columns) or node.physical_type is None:
                raise ValueError("Column chunk does not match the Parquet schema")
            # Only revisit the footer for values DuckDB cannot represent exactly.
            scale = node.wide_decimal_scale
            temporal = node.temporal
            sentinel = lower in ("infinity", "-infinity") or upper in (
                "infinity",
                "-infinity",
            )
            if index in numeric and (
                scale is not None
                or (index in floats and (lower is None or upper is None))
                or index in raw_timestamps
                or (temporal and sentinel)
            ):
                if bounds is None:
                    bounds = raw_bounds(path, numeric)
                if (group_id, index) not in bounds:
                    raise ValueError("Inconsistent Parquet column statistics")
                raw_min, raw_max = bounds[group_id, index]
                if scale is not None:
                    lower = _decimal(raw_min, scale)
                    upper = _decimal(raw_max, scale)
                elif temporal:
                    lower = _temporal_bound(raw_min, temporal)
                    upper = _temporal_bound(raw_max, temporal)
                else:
                    lower = _float_bound(lower, raw_min, floats[index])
                    upper = _float_bound(upper, raw_max, floats[index])
            size += compressed
            columns.append(
                ColumnChunk(
                    node.path,
                    node.physical_type,
                    node.logical_type,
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


def read_row_groups(
    connection: duckdb.DuckDBPyConnection, path: Path, schema: tuple[SchemaNode, ...]
) -> tuple[RowGroup, ...]:
    """Pair chunks with the original schema by leaf ordinal, never by splitting names."""
    leaves = tuple(node for node in schema if node.physical_type is not None)
    try:
        return _groups(path, leaves, _duckdb_chunks(connection, path))
    except duckdb.ConversionException:
        timestamps = {
            i
            for i, node in enumerate(leaves)
            if node.temporal
            and node.temporal.kind == "TIMESTAMP"
            and node.temporal.unit in ("MILLIS", "MICROS")
        }
        if not timestamps:
            raise
        with without_timestamp_bounds(path, timestamps) as scratch:
            return _groups(
                path,
                leaves,
                _duckdb_chunks(connection, scratch),
                raw_timestamps=timestamps,
            )
