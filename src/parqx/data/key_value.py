"""Read ordered file-level metadata from the Parquet footer."""

from dataclasses import dataclass
from pathlib import Path

import duckdb

from parqx.data._footer import missing_values
from parqx.data.duckdb import literal_path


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
    connection: duckdb.DuckDBPyConnection, path: Path
) -> tuple[KeyValue, ...]:
    """Keep all file-level entries in order, including duplicate keys."""
    rows = connection.execute(
        "SELECT key, value FROM parquet_kv_metadata(?)", [literal_path(path)]
    ).fetchall()
    # DuckDB returns b"" for both absent and explicitly empty values.
    missing: set[int] = set()
    if any(value == b"" for _, value in rows):
        missing = missing_values(path, len(rows))
    return tuple(
        KeyValue(
            _text_or_bytes(key),
            None if i in missing or value is None else _text_or_bytes(value),
        )
        for i, (key, value) in enumerate(rows)
    )
