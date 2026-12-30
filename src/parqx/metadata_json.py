"""Complete, unformatted Parquet metadata for scripts."""

import orjson

from parqx.data.metadata import ParquetMetadata
from parqx.data.row_groups import ColumnChunk, RowGroup


def _value(value: str | bytes | None) -> str | dict[str, str] | None:
    return {"hex": value.hex()} if isinstance(value, bytes) else value


def _column(column: ColumnChunk) -> dict[str, object]:
    stats = column.statistics
    return {
        "path": column.path,
        "physical_type": column.physical_type,
        "logical_type": column.logical_type,
        "compression": column.compression,
        "statistics": {
            "min": stats.min,
            "max": stats.max,
            "null_count": stats.null_count,
        },
    }


def _group(group: RowGroup) -> dict[str, object]:
    return {
        "id": group.id,
        "num_rows": group.num_rows,
        "compressed_size_bytes": group.compressed_size_bytes,
        "compression": group.compression,
        "columns": [_column(column) for column in group.columns],
    }


def encode_report(path: str, metadata: ParquetMetadata) -> bytes:
    """Serialize the public fields of one file, preserving raw text and order."""
    return orjson.dumps(
        {
            "file": path,
            "file_size_bytes": metadata.file_size_bytes,
            "num_rows": metadata.num_rows,
            "num_columns": metadata.num_columns,
            "num_row_groups": metadata.num_row_groups,
            "created_by": metadata.created_by,
            "schema": [
                {
                    "path": node.path,
                    "physical_type": node.physical_type,
                    "logical_type": node.logical_type,
                    "repetition": node.repetition,
                }
                for node in metadata.schema
            ],
            "row_groups": [_group(group) for group in metadata.row_groups],
            "key_value_metadata": [
                {"key": _value(entry.key), "value": _value(entry.value)}
                for entry in metadata.key_value_metadata
            ],
        }
    )
