"""Read ordered file-level metadata from the Parquet footer."""

from collections.abc import Iterator
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path
from typing import BinaryIO

import duckdb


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


@dataclass(frozen=True, slots=True)
class KeyValue:
    """A file-level entry with UTF-8 text or the original non-UTF-8 bytes."""

    key: str | bytes
    value: str | bytes | None


def _text_or_bytes(raw: bytes) -> str | bytes:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw


def read_key_values(
    connection: duckdb.DuckDBPyConnection, literal_path: str
) -> tuple[KeyValue, ...]:
    """Keep all file-level entries in order, including duplicate keys."""
    rows = connection.execute(
        "SELECT file_name, key, value FROM parquet_kv_metadata(?)", [literal_path]
    ).fetchall()
    # DuckDB returns b"" for both absent and explicitly empty values.
    missing: set[int] = set()
    if any(value == b"" for _, _, value in rows):
        missing = _missing_values(Path(rows[0][0]), len(rows))
    return tuple(
        KeyValue(
            _text_or_bytes(key),
            None if i in missing or value is None else _text_or_bytes(value),
        )
        for i, (_, key, value) in enumerate(rows)
    )


def _missing_values(path: Path, count: int) -> set[int]:
    """Read only field presence from the compact Thrift footer when ambiguous."""
    # Field IDs follow parquet-format/src/main/thrift/parquet.thrift.
    # Wire types follow apache/thrift's doc/specs/thrift-compact-protocol.md.
    with path.open("rb") as file:
        end = file.seek(-8, 2)
        start = end - int.from_bytes(file.read(4), "little")
        if start < 4 or file.read(4) != b"PAR1":
            raise ValueError("Invalid Parquet footer")
        file.seek(start)
        for field, kind in _fields(file):
            # FileMetaData.key_value_metadata is field 5, a list of structs.
            if (field, kind) == (5, _CompactType.LIST):
                if _list_header(file) != (count, _CompactType.STRUCT):
                    break
                missing = {i for i in range(count) if not _has_value(file)}
                if file.tell() <= end:
                    return missing
                break
            _skip(file, kind)
    raise ValueError("Inconsistent Parquet key-value metadata")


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
