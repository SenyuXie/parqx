"""Stored Parquet field paths, types and repetition rules."""

import re
from dataclasses import dataclass
from pathlib import Path

import duckdb

from parqx.data.duckdb import literal_path


@dataclass(frozen=True, slots=True)
class TemporalType:
    """Stored time semantics used to interpret integer statistics."""

    kind: str
    unit: str
    adjusted_to_utc: bool

    def __str__(self) -> str:
        """Render the stored logical annotation for both interfaces."""
        if self.kind == "DATE":
            return self.kind
        utc = "true" if self.adjusted_to_utc else "false"
        return f"{self.kind}({self.unit}, isAdjustedToUTC={utc})"


@dataclass(frozen=True, slots=True)
class SchemaNode:
    """A group or leaf with its original field names below the file root."""

    path: tuple[str, ...]
    physical_type: str | None
    logical_type: str | None
    repetition: str
    wide_decimal_scale: int | None = None
    temporal: TemporalType | None = None


def _temporal(logical: str | None, converted: str | None) -> TemporalType | None:
    if logical == "DateType()" or converted == "DATE":
        return TemporalType("DATE", "DAYS", False)
    if logical is None and converted in (
        "TIME_MILLIS",
        "TIME_MICROS",
        "TIMESTAMP_MILLIS",
        "TIMESTAMP_MICROS",
    ):
        kind, unit = converted.split("_")
        return TemporalType(kind, unit, True)
    # DuckDB prints all three units, with <null> for each unused one.
    time = re.match(
        r"(Time|Timestamp)Type\(isAdjustedToUTC=([01]), unit=TimeUnit\("
        r".*?(MILLIS|MICROS|NANOS)=[A-Z]",
        logical or "",
    )
    if time:
        kind, adjusted, unit = time.groups()
        return TemporalType(kind.upper(), unit, adjusted == "1")
    return None


def _annotation(
    logical: str | None, converted: str | None, precision: int | None, scale: int | None
) -> str | None:
    if precision is not None and scale is not None:
        return f"DECIMAL({precision}, {scale})"
    # Older writers may only set converted_type.
    if logical is None or (logical.startswith("IntType(") and converted):
        return converted
    if logical.endswith("Type()"):
        return logical.removesuffix("Type()").upper()
    # DuckDB prints the integer width as a single byte, even for 32 (space).
    integer = re.fullmatch(r"IntType\(bitWidth=(.), isSigned=([01])\)", logical)
    if integer and (width := ord(integer[1])) in (8, 16, 32, 64):
        kind = "INT" if integer[2] == "1" else "UINT"
        return f"{kind}_{width}"
    return logical


def read_schema(
    connection: duckdb.DuckDBPyConnection, file_path: Path
) -> tuple[SchemaNode, ...]:
    """Walk the footer in file order without opening a browsing relation."""
    rows = connection.execute(
        """
        SELECT name, type, num_children, repetition_type,
               logical_type, converted_type, precision, scale
        FROM parquet_schema(?)
        WHERE column_id > 0
        ORDER BY column_id
        """,
        [literal_path(file_path)],
    ).fetchall()
    # The footer stores a depth-first traversal with immediate child counts.
    # Keep only groups with children left to visit.
    groups: list[tuple[tuple[str, ...], int]] = []
    nodes: list[SchemaNode] = []
    for name, physical, children, repetition, logical, legacy, prec, scale in rows:
        parent: tuple[str, ...] = ()
        if groups:
            parent, remaining = groups.pop()
            if remaining > 1:
                groups.append((parent, remaining - 1))
        path = (*parent, name)
        temporal = _temporal(logical, legacy)
        annotation = (
            str(temporal)
            if temporal and logical
            else _annotation(logical, legacy, prec, scale)
        )
        # DuckDB converts decimals above precision 38 to floating point.
        wide_scale = scale if prec is not None and prec > 38 else None
        nodes.append(
            SchemaNode(path, physical, annotation, repetition, wide_scale, temporal)
        )
        if children:
            groups.append((path, children))
    return tuple(nodes)
