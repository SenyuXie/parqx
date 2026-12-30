# Parqx

Parqx is a terminal application for inspecting Parquet files and exploring data through SQL.

## Language

**Source**:
A Parquet input with an assigned SQL table name. A ready source remains available to queries after its tab closes.

**Source tab**:
The tab for inspecting a single source and browsing its rows and cell values.

**Query workspace**:
A workspace that pairs SQL text with its query result for repeated editing, execution, and inspection. Each query workspace is independent.

**SQL draft**:
The editable SQL text in a query workspace. It may differ from the SQL that produced the current result.

**Current result**:
The data from a query workspace's most recent successful execution. Editing the SQL draft or a subsequent execution failure preserves this data; a successful execution returning zero rows replaces it with an empty result.

**Query preview**:
The rows retained for inspection from a successful SQL query. A preview is truncated when its row or byte budget causes it to omit rows from the query output.

**Data column**:
A top-level field in a **Source tab** or **Current result**. This excludes the table's row index and fields nested inside a value.

**Parquet metadata**:
Information about a single file, including its size, writer, row count, **Parquet schema**, **Row groups** and **File key-value metadata**.

**Parquet schema**:
The field names, nesting, types and repetition rules stored in a Parquet file. Names and types can differ from those shown in a **Source tab**.

**Parquet field path**:
The ordered field names from a top-level field to a node in the **Parquet schema**. A dot inside a field name stays part of that name.

**Leaf column**:
A primitive field in the **Parquet schema**. A single nested **Data column** can contain several leaf columns.

**Row group**:
A horizontal partition of a Parquet file's rows containing one **Column chunk** per **Leaf column**.

**Column chunk**:
The portion of one **Leaf column** stored in one **Row group**. Each chunk has its own compression codec.

**Row group compressed size**:
The sum of the compressed sizes of all **Column chunks** in one **Row group**.

**Column statistics**:
Optional information recorded for a **Column chunk**, including lower and upper bounds and a null count. A missing null count is distinct from zero.

**File key-value metadata**:
The ordered key-value entries attached to a Parquet file as a whole, including entries supplied by users and writing tools.

**Row value**:
A table row treated as a special Struct value whose fields correspond to the row's columns. Row values and cell values share the same value browsing model.

**Browse root**:
A cell value or row value explicitly selected as the starting point for value browsing. It may differ from the value currently under the table cursor.

**Browse path**:
The sequence of fields or elements traversed from the browse root to the value currently being inspected.

**Highlighted child**:
The direct child currently targeted for opening in a container shown by the value browser. Its position among that container's children identifies it even when field names or Map keys repeat.
