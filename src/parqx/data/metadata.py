"""Read stored Parquet metadata independently of the browsing schema."""

from dataclasses import dataclass
from glob import escape as escape_glob
from os.path import samestat
from pathlib import Path
from stat import S_ISREG

from parqx.data.duckdb import connect
from parqx.data.key_value import KeyValue, read_key_values
from parqx.data.row_groups import RowGroup, read_row_groups
from parqx.data.schema import SchemaNode, read_schema


@dataclass(frozen=True, slots=True)
class ParquetMetadata:
    """Stored fields and whole-file counts, including empty row groups."""

    file_size_bytes: int
    num_rows: int
    num_row_groups: int
    created_by: str | None
    schema: tuple[SchemaNode, ...]
    row_groups: tuple[RowGroup, ...]
    key_value_metadata: tuple[KeyValue, ...]

    @property
    def num_columns(self) -> int:
        """Count only the schema root's immediate children."""
        return sum(len(node.path) == 1 for node in self.schema)


def read_metadata(path: Path, *, memory_limit: str, threads: int) -> ParquetMetadata:
    """Read the file footer in one bounded connection without scanning rows."""
    stat = path.stat()
    if not S_ISREG(stat.st_mode):
        raise OSError(f"Not a regular file: {path}")
    # DuckDB expands patterns even in bound parameters. The footer must belong
    # to the exact path whose size we just read.
    literal_path = escape_glob(str(path))
    with connect(memory_limit=memory_limit, threads=threads) as connection:
        row = connection.execute(
            """
            SELECT file_name, num_rows, num_row_groups, created_by
            FROM parquet_file_metadata(?)
            """,
            [literal_path],
        ).fetchone()
        if row is None:
            raise ValueError("The Parquet file has no metadata")
        file_name, num_rows, num_row_groups, created_by = row
        schema = read_schema(connection, literal_path)
        row_groups = read_row_groups(connection, literal_path, schema)
        entries = read_key_values(connection, literal_path)
    if not samestat(stat, Path(file_name).stat()):
        raise ValueError("DuckDB returned metadata for a different file")
    return ParquetMetadata(
        stat.st_size, num_rows, num_row_groups, created_by, schema, row_groups, entries
    )
