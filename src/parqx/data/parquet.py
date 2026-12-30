"""DuckDB metadata and bounded, ordered windows from one Parquet file."""

from __future__ import annotations

from pathlib import Path

import pyarrow as pa

from parqx.data.duckdb import connect, read_preview
from parqx.data.metadata import ParquetMetadata, read_metadata
from parqx.data.view import DataPage

_BATCH_ROWS = 256


class ParquetSource:
    """A file's metadata snapshot, with no retained connection or decoded data.

    Each window owns its DuckDB connection and finishes on its worker thread.
    Arrow retains only the bounded result for the UI.
    """

    def __init__(
        self,
        path: Path,
        *,
        page_rows: int,
        page_bytes: int,
        memory_limit: str,
        threads: int,
    ) -> None:
        """Read row count and DuckDB's output schema without scanning data rows."""
        if min(page_rows, page_bytes) < 1:
            raise ValueError("Page budgets must be positive")
        self.path = path
        self._memory_limit = memory_limit
        self._threads = threads
        self.page_rows = page_rows
        self.page_bytes = page_bytes
        self._fingerprint = self._file_fingerprint()
        with connect(
            memory_limit=self._memory_limit, threads=self._threads
        ) as connection:
            unsupported = connection.execute(
                "SELECT name, precision FROM parquet_schema(?) "
                "WHERE precision > 38 LIMIT 1",
                [str(path)],
            ).fetchone()
            if unsupported is not None:
                raise ValueError(
                    f"Column {unsupported[0]!r} has decimal precision "
                    f"{unsupported[1]}; DuckDB browsing supports at most 38."
                )
            metadata_rows = connection.execute(
                "SELECT num_rows FROM parquet_file_metadata(?)", [str(path)]
            ).fetchall()
            if not metadata_rows:
                raise ValueError("The Parquet file has no metadata")
            self.row_count = int(metadata_rows[0][0])
            relation = connection.read_parquet(
                str(self.path), hive_partitioning=False
            ).limit(0)
            with relation.to_arrow_reader(_BATCH_ROWS) as reader:
                self.schema = reader.schema
        self._check_unchanged()

    def _file_fingerprint(self) -> tuple[int, int, int, int]:
        stat = self.path.stat()
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns

    def _check_unchanged(self) -> None:
        if self._file_fingerprint() != self._fingerprint:
            raise OSError("The source file changed. Reopen it to continue browsing.")

    def read_metadata(self) -> ParquetMetadata:
        """Inspect the file backing this source with its existing read limits."""
        self._check_unchanged()
        try:
            return read_metadata(
                self.path, memory_limit=self._memory_limit, threads=self._threads
            )
        finally:
            # A replacement can also cause the footer read itself to fail.
            self._check_unchanged()

    def read_window(self, start: int, stop: int) -> DataPage:
        """Read an ordered window within the row and retained-byte budgets.

        One oversized row is allowed to ensure forward progress. DuckDB execution
        memory and Arrow decoding are separate from the retained-byte budget.
        """
        start = max(0, min(start, self.row_count))
        stop = min(max(start, stop), start + self.page_rows, self.row_count)
        if start == stop:
            return DataPage(start, pa.Table.from_batches([], schema=self.schema))
        self._check_unchanged()
        with connect(
            memory_limit=self._memory_limit, threads=self._threads
        ) as connection:
            # Insertion order is enabled by connect(). OFFSET also works when the
            # file contains a real column named file_row_number.
            relation = connection.read_parquet(
                str(self.path), hive_partitioning=False
            ).limit(stop - start, offset=start)
            with relation.to_arrow_reader(_BATCH_ROWS) as reader:
                table, _ = read_preview(
                    reader, row_limit=stop - start, byte_limit=self.page_bytes
                )
        self._check_unchanged()
        return DataPage(start, table)
