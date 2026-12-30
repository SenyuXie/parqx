---
status: accepted
---

# Inspect Parquet metadata independently of the browsing schema

The Metadata dialog and `parqx metadata` describe the same file as written. Both use the stored Parquet schema and the statistics recorded for each column chunk. File size comes from the filesystem. Neither interface scans rows to fill gaps or combines bounds across row groups.

Reusing the browsing schema would be convenient, but the read layer can rename fields and change types. A file containing `A` and `a` can appear in the table as `A` and `a_1`. The metadata must report both original names. [ADR 0001](0001-unified-row-and-cell-value-browsing.md#data-boundary) still governs the values selected in the table.

This separation lets the CLI describe a readable footer even when a column type prevents row browsing. The dialog remains scoped to a ready source tab. A query result can combine several files and has no single Parquet schema.

The JSON representation preserves field paths as arrays of names, so `["sepal.length"]` and `["sepal", "length"]` remain distinct. Bounds use strings to retain decimal scale and time precision. Counts and byte sizes use integers. A missing statistic is `null`, distinct from a recorded zero.
