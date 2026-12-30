"""Stored row group summaries from Parquet column chunks."""

from dataclasses import dataclass

import duckdb


@dataclass(frozen=True, slots=True)
class RowGroup:
    """One row group's position, row count and compressed storage."""

    id: int
    num_rows: int
    compressed_size_bytes: int
    compression: str


def read_row_groups(
    connection: duckdb.DuckDBPyConnection, literal_path: str
) -> tuple[RowGroup, ...]:
    """Summarize the column chunks of each row group in file order."""
    rows = connection.execute(
        """
        SELECT row_group_id, row_group_num_rows, sum(total_compressed_size),
               CASE WHEN min(compression) = max(compression)
                    THEN min(compression) ELSE 'Mixed' END
        FROM parquet_metadata(?)
        GROUP BY row_group_id, row_group_num_rows
        ORDER BY row_group_id
        """,
        [literal_path],
    ).fetchall()
    return tuple(RowGroup(*row) for row in rows)
