"""Ordered file-level Parquet metadata."""

from glob import escape
from pathlib import Path

from parqx.data.duckdb import connect
from parqx.data.key_value import KeyValue, read_key_values


def test_file_without_entries(iris_parquet: Path) -> None:
    with connect(memory_limit="64MB", threads=1) as connection:
        assert read_key_values(connection, escape(str(iris_parquet))) == ()


def test_entries_preserve_order_repeated_keys_and_binary_data(
    entries_parquet: Path,
) -> None:
    with connect(memory_limit="64MB", threads=1) as connection:
        entries = read_key_values(connection, escape(str(entries_parquet)))
    assert entries[:2] == (KeyValue("tag", "first"), KeyValue("tag", "second"))
    assert entries[4:7] == (
        KeyValue("00ff", "00ff"),
        KeyValue(b"\x00\xff", b"\x00\xff"),
        KeyValue("json", '{"count": 2}'),
    )
    assert entries[-2] == KeyValue(
        "notes", "[bold]你好[/bold]\n\x1b[31m" + "Ω" * 2500 + "\nEND OF NOTES"
    )
    assert entries[-1].key == "ARROW:schema"


def test_absent_value_is_distinct_from_empty_text(entries_parquet: Path) -> None:
    path = entries_parquet.rename(entries_parquet.with_name("entries[1].parquet"))
    with connect(memory_limit="64MB", threads=1) as connection:
        entries = read_key_values(connection, escape(str(path)))
    assert entries[2:4] == (KeyValue("empty", ""), KeyValue("missing", None))
