"""Parquet schema paths and annotations as stored in the footer."""

from glob import escape as escape_glob
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from parqx.data.duckdb import connect
from parqx.data.schema import SchemaNode, read_schema


def schema_of(path: Path) -> tuple[SchemaNode, ...]:
    with connect(memory_limit="64MB", threads=1) as connection:
        return read_schema(connection, escape_glob(str(path)))


def test_typed_empty_file_retains_groups_and_leaves(empty_parquet: Path) -> None:
    assert schema_of(empty_parquet) == (
        SchemaNode(("id",), "INT64", None, "OPTIONAL"),
        SchemaNode(("profile",), None, None, "OPTIONAL"),
        SchemaNode(("profile", "name"), "BYTE_ARRAY", "STRING", "OPTIONAL"),
        SchemaNode(("profile", "active"), "BOOLEAN", None, "OPTIONAL"),
        SchemaNode(("note",), "BYTE_ARRAY", "STRING", "OPTIONAL"),
    )


def test_iris_keeps_literal_dots_and_legacy_annotations(iris_parquet: Path) -> None:
    nodes = schema_of(iris_parquet)
    assert nodes[0] == SchemaNode(("sepal.length",), "DOUBLE", None, "OPTIONAL")
    assert nodes[-1] == SchemaNode(("variety",), "BYTE_ARRAY", "UTF8", "OPTIONAL")


def test_precision_and_signedness_survive_type_conversion(tmp_path: Path) -> None:
    path = tmp_path / "precise.parquet"
    table = pa.table(
        {
            "A": pa.array([], type=pa.decimal256(50, 2)),
            "a": pa.array([], type=pa.uint64()),
        }
    )
    pq.write_table(table, path)
    assert schema_of(path) == (
        SchemaNode(
            ("A",),
            "FIXED_LEN_BYTE_ARRAY",
            "DECIMAL(50, 2)",
            "OPTIONAL",
            wide_decimal_scale=2,
        ),
        SchemaNode(("a",), "INT64", "UINT_64", "OPTIONAL"),
    )


def test_integer_width_and_sign_without_legacy_annotations(tmp_path: Path) -> None:
    path = tmp_path / "integers.parquet"
    table = pa.table(
        {"tiny": pa.array([1], type=pa.int8()), "wide": pa.array([2], type=pa.uint64())}
    )
    pq.write_table(table, path, store_schema=False)

    # PyArrow writes both annotations. Remove converted_type (field 6) and
    # change the compact field delta for logicalType (field 10) from 4 to 6.
    data = path.read_bytes()
    start = len(data) - 8 - int.from_bytes(data[-8:-4], "little")
    footer = data[start:-8].replace(b"tiny\x25\x1e\x4c", b"tiny\x6c", 1)
    footer = footer.replace(b"wide\x25\x1c\x4c", b"wide\x6c", 1)
    assert len(footer) == len(data[start:-8]) - 4
    path.write_bytes(
        data[:start] + footer + len(footer).to_bytes(4, "little") + b"PAR1"
    )

    assert schema_of(path) == (
        SchemaNode(("tiny",), "INT32", "INT_8", "OPTIONAL"),
        SchemaNode(("wide",), "INT64", "UINT_64", "OPTIONAL"),
    )


def test_map_repetition_and_literal_and_nested_paths(tmp_path: Path) -> None:
    path = tmp_path / "map.parquet"
    table = pa.table(
        {
            "m.key_value": ["text"],
            "m": pa.array([[("x", 1)]], type=pa.map_(pa.string(), pa.int64())),
            "after": [True],
        }
    )
    pq.write_table(table, path)
    assert schema_of(path) == (
        SchemaNode(("m.key_value",), "BYTE_ARRAY", "STRING", "OPTIONAL"),
        SchemaNode(("m",), None, "MAP", "OPTIONAL"),
        SchemaNode(("m", "key_value"), None, None, "REPEATED"),
        SchemaNode(("m", "key_value", "key"), "BYTE_ARRAY", "STRING", "REQUIRED"),
        SchemaNode(("m", "key_value", "value"), "INT64", None, "OPTIONAL"),
        SchemaNode(("after",), "BOOLEAN", None, "OPTIONAL"),
    )


def test_temporal_annotations_identify_unit_and_utc_adjustment(tmp_path: Path) -> None:
    path = tmp_path / "time.parquet"
    table = pa.table(
        {
            "clock": pa.array([0], type=pa.time32("ms")),
            "instant": pa.array([0], type=pa.timestamp("ns", "UTC")),
        }
    )
    pq.write_table(table, path)
    clock, instant = schema_of(path)
    assert clock.logical_type == "TIME(MILLIS, isAdjustedToUTC=false)"
    assert instant.logical_type == "TIMESTAMP(NANOS, isAdjustedToUTC=true)"
