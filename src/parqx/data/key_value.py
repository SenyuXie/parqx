"""Read ordered file-level metadata from the Parquet footer."""

from dataclasses import dataclass
from pathlib import Path

import duckdb

from parqx.data._footer import missing_values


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
        missing = missing_values(Path(rows[0][0]), len(rows))
    return tuple(
        KeyValue(
            _text_or_bytes(key),
            None if i in missing or value is None else _text_or_bytes(value),
        )
        for i, (_, key, value) in enumerate(rows)
    )
