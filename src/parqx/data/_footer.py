"""Recover optional fields that footer readers omit or convert lossily.

Field IDs follow parquet-format/src/main/thrift/parquet.thrift.
Wire types follow apache/thrift's doc/specs/thrift-compact-protocol.md.
"""

from collections.abc import Generator, Iterator
from contextlib import contextmanager
from enum import IntEnum
from pathlib import Path
from shutil import copyfileobj
from tempfile import TemporaryDirectory
from typing import BinaryIO


class _CompactType(IntEnum):
    """Thrift compact wire types used in the Parquet footer."""

    TRUE = 1
    FALSE = 2
    BYTE = 3
    I16 = 4
    I32 = 5
    I64 = 6
    DOUBLE = 7
    BINARY = 8
    LIST = 9
    STRUCT = 12


def _seek_footer(file: BinaryIO) -> int:
    """Position the stream at the footer and return its exclusive end."""
    end = file.seek(-8, 2)
    start = end - int.from_bytes(file.read(4), "little")
    if start < 4 or file.read(4) != b"PAR1":
        raise ValueError("Invalid Parquet footer")
    file.seek(start)
    return end


@contextmanager
def _footer(path: Path) -> Generator[BinaryIO]:
    with path.open("rb") as file:
        end = _seek_footer(file)
        yield file
        if file.tell() > end:
            raise ValueError("Truncated Parquet footer")


def _struct_list(file: BinaryIO, target: int) -> Iterator[int]:
    """Yield each index while the caller consumes the corresponding struct."""
    for field, kind in _fields(file):
        if (field, kind) == (target, _CompactType.LIST):
            count, item = _list_header(file)
            if item != _CompactType.STRUCT:
                raise ValueError("Expected a list of Parquet metadata structs")
            yield from range(count)
        else:
            _skip(file, kind)


def missing_values(path: Path, count: int) -> set[int]:
    """Check file-level KeyValue.value presence when DuckDB reports empty bytes."""
    with _footer(path) as file:
        # FileMetaData.key_value_metadata is field 5.
        missing: set[int] = set()
        seen = 0
        for index in _struct_list(file, 5):
            if not _has_value(file):
                missing.add(index)
            seen += 1
        if seen != count:
            raise ValueError("Inconsistent Parquet key-value metadata")
        return missing


type Bounds = tuple[bytes | None, bytes | None]


def _chunks(file: BinaryIO, columns: set[int]) -> Iterator[tuple[int, int]]:
    # FileMetaData.row_groups (4) -> RowGroup.columns (1).
    for group in _struct_list(file, 4):
        for column in _struct_list(file, 1):
            if column in columns:
                yield group, column
            else:
                _skip(file, _CompactType.STRUCT)


def _bound_fields(
    file: BinaryIO, path: tuple[int, ...] = (3, 12)
) -> Iterator[tuple[int, int]]:
    # ColumnChunk.meta_data (3) -> ColumnMetaData.statistics (12).
    for field, kind in _fields(file):
        if path and (field, kind) == (path[0], _CompactType.STRUCT):
            yield from _bound_fields(file, path[1:])
        elif not path and field in (1, 2, 5, 6) and kind == _CompactType.BINARY:
            length = _varint(file, 31)
            # Only fixed-size numeric statistics are requested here.
            if length > 1024:
                raise ValueError("Oversized numeric statistic in Parquet footer")
            yield field, length
        else:
            _skip(file, kind)


def raw_bounds(path: Path, columns: set[int]) -> dict[tuple[int, int], Bounds]:
    """Read binary bounds independently for selected leaf ordinals."""
    bounds: dict[tuple[int, int], Bounds] = {}
    with _footer(path) as file:
        for key in _chunks(file, columns):
            values = {field: file.read(size) for field, size in _bound_fields(file)}
            # Prefer min_value/max_value over deprecated min/max for each bound.
            bounds[key] = values.get(6, values.get(2)), values.get(5, values.get(1))
    return bounds


@contextmanager
def without_timestamp_bounds(path: Path, columns: set[int]) -> Generator[Path]:
    """Give DuckDB a private footer-only copy with safe placeholder timestamps.

    An out-of-range timestamp aborts parquet_metadata even when the query
    excludes that column. Preserve every other field, including single-sided
    bounds. The caller reads the selected timestamps from the original footer.
    """
    with TemporaryDirectory(prefix="parqx-footer-") as directory:
        scratch = Path(directory) / "metadata.parquet"
        with path.open("rb") as source, scratch.open("x+b") as copy:
            _seek_footer(source)
            copy.write(b"PAR1")
            copyfileobj(source, copy)
            end = _seek_footer(copy)
            for _ in _chunks(copy, columns):
                for _, length in _bound_fields(copy):
                    if length != 8 or copy.tell() + length > end:
                        raise ValueError("Invalid Parquet timestamp bound")
                    copy.write(bytes(8))
        yield scratch


def _has_value(file: BinaryIO) -> bool:
    # Each KeyValue struct has a required key (1) and an optional value (2).
    present = False
    for field, kind in _fields(file):
        if field == 2:
            present = True
        _skip(file, kind)
    return present


def _byte(file: BinaryIO) -> int:
    raw = file.read(1)
    if not raw:
        raise ValueError("Truncated Parquet footer")
    return raw[0]


def _varint(file: BinaryIO, bits: int = 64) -> int:
    value = 0
    for shift in range(0, bits, 7):
        byte = _byte(file)
        value |= (byte & 127) << shift
        if byte < 128 and value < 1 << bits:
            return value
    raise ValueError("Invalid integer in Parquet footer")


def _fields(file: BinaryIO) -> Iterator[tuple[int, int]]:
    """Yield compact field IDs and types. The caller consumes each payload."""
    field = 0
    while header := _byte(file):
        delta = header >> 4
        if delta:
            field += delta
        else:
            encoded = _varint(file, 16)
            field = (encoded >> 1) ^ -(encoded & 1)
        yield field, header & 15


def _list_header(file: BinaryIO) -> tuple[int, int]:
    header = _byte(file)
    count = header >> 4
    return (_varint(file, 31) if count == 15 else count), header & 15


def _skip(file: BinaryIO, kind: int, depth: int = 0) -> None:
    """Skip compact types used by Parquet without copying payloads."""
    if depth > 64:
        raise ValueError("Excessive nesting in Parquet footer")
    match kind:
        case _CompactType.TRUE | _CompactType.FALSE:
            return
        case _CompactType.BYTE:
            file.seek(1, 1)
        case _CompactType.I16 | _CompactType.I32 | _CompactType.I64:
            _varint(file)
        case _CompactType.DOUBLE:
            file.seek(8, 1)
        case _CompactType.BINARY:
            file.seek(_varint(file, 31), 1)
        case _CompactType.LIST:
            count, item = _list_header(file)
            if item in (_CompactType.TRUE, _CompactType.FALSE, _CompactType.BYTE):
                file.seek(count, 1)
            else:
                for _ in range(count):
                    _skip(file, item, depth + 1)
        case _CompactType.STRUCT:
            for _, item in _fields(file):
                _skip(file, item, depth + 1)
        case _:
            raise ValueError("Unknown compact type in Parquet footer")
