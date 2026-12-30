"""Read stored Parquet metadata independently of the browsing schema."""

from dataclasses import dataclass
from glob import escape as escape_glob
from os.path import samestat
from pathlib import Path
from stat import S_ISREG

from parqx.data.duckdb import connect


@dataclass(frozen=True, slots=True)
class ParquetOverview:
    """File length and counts for the whole file, including empty row groups."""

    file_size_bytes: int
    num_rows: int
    num_columns: int
    num_row_groups: int
    created_by: str | None


def read_overview(path: Path, *, memory_limit: str, threads: int) -> ParquetOverview:
    """Count the schema root's immediate children without opening any data pages."""
    stat = path.stat()
    if not S_ISREG(stat.st_mode):
        raise OSError(f"Not a regular file: {path}")
    # DuckDB expands patterns even in bound parameters. The footer must belong
    # to the exact path whose size we just read.
    literal_path = escape_glob(str(path))
    with connect(memory_limit=memory_limit, threads=threads) as connection:
        row = connection.execute(
            """
            SELECT file_name, num_rows, num_children, num_row_groups, created_by
            FROM parquet_file_metadata($1)
            JOIN parquet_schema($1) USING (file_name)
            WHERE column_id = 0
            """,
            [literal_path],
        ).fetchone()
    if row is None:
        raise ValueError("The Parquet file has no metadata")
    file_name, num_rows, num_columns, num_row_groups, created_by = row
    if not samestat(stat, Path(file_name).stat()):
        raise ValueError("DuckDB returned metadata for a different file")
    return ParquetOverview(
        stat.st_size, num_rows, num_columns, num_row_groups, created_by
    )
