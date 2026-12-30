# Tests

Before publishing changes, run the same checks as CI from the repository root:

```sh
uv run --locked poe check
```

Poe tasks in `pyproject.toml` define the commands shared with CI. `check` runs
lint/format checks, both type checkers, the full test suite, and isolated
wheel/sdist smoke tests, stopping at the first failure. Package checks use
`scripts/check_package.py` to build into a temporary directory so previous
artifacts cannot affect the result.

For one CI job, replace `check` with `lint`, `typecheck`, `full`, `core`, or
`package`. By default, `full` runs all tests and `core` runs unit and smoke
tests. Both accept additional pytest arguments, for example
`uv run --locked poe full -k value_browser`. `typecheck` covers application code,
tests, and helper scripts. Poe and the project checks use the locked development
environment. Run `check` before publishing even when focused checks were
sufficient during development.

## Coverage reports

Run `uv run --locked poe coverage` from the repository root to measure statement
and branch coverage for `parqx` across the unit, integration, and smoke tests.
The terminal report lists missing lines and branch destinations for each module.
Open `htmlcov/index.html` to inspect highlighted source lines and partial
branches, or use `coverage.xml` for tools that consume Cobertura XML. The same
test run produces all three reports. Use `poe full` or `poe check` for routine
validation and `poe coverage` when you need a report.

## Test layout

Each behavior belongs at the lowest layer that can verify it:

| Directory | Responsibility | CI coverage |
| --- | --- | --- |
| `unit/` | Source identity, Arrow data and memory bounds, SQL engine, CLI arguments, widget logic and native resource cleanup without mounting an app | Every test job |
| `integration/` | Mounted Textual widgets, multi-file workflows, input/focus, background reads and query lifecycle races | Linux / Python 3.12 |
| `smoke/` | Open a real Parquet file, navigate, run SQL, confirm workspace closure and quit | Every test job |
| `distribution/` | Installed modules, metadata, console entry point, typing marker and Arrow/DuckDB integration | Isolated wheel and sdist jobs, including releases |

Place unit tests beside tests of the same application package. The `config/`,
`data/` and `tui/` directories under `unit/` mirror `src/parqx/`. Tests for
top-level modules such as the catalog, CLI and SQL queries live directly
under `unit/`.

In the TUI, `table/` owns column geometry, rendering and the table with its
value sidebar. `values/` owns the selected row or cell, navigation and the
readers. `sources/` owns source tabs, the source tree and page scheduling.
`query/` owns the SQL workspace, query delivery and close confirmation.
`tui/app.py` coordinates tabs and background work.

Find mounted tests by the feature under test:

| Integration path | What belongs here |
| --- | --- |
| `integration/sources/` | Source discovery, tree navigation, reopening files, and page reads |
| `integration/query/` | SQL editing, execution, feedback, workspace layout, and close confirmation |
| `integration/values/` | Value selection, nested navigation, rendering, large values, and inspection across workspaces |
| `integration/` | Cross-feature scenarios such as application budget wiring and the empty workspace |

Keep fixtures in the nearest `conftest.py` shared by their consumers. The root
`conftest.py` supplies the small Parquet file used by all three pytest suites.
`integration/values/conftest.py` owns the specialized Arrow and Parquet inputs
for value inspection. `helpers.py` holds UI actions shared with the smoke test.
Run a feature group directly, for example
`uv run --locked pytest -q tests/integration/values`.

The value snapshot tests render a mounted table and sidebar at fixed terminal
sizes. Their SVG baselines in `__snapshots__/` use the snapshot plugin's
`.raw` extension. When a snapshot changes, open `snapshot_report.html` to
compare the two renderings. After reviewing an intended change, run
`uv run --locked pytest tests/integration/values/test_value_snapshots.py --snapshot-update`
and include the updated baselines with the change.

## What to test at each layer

`parqx.config.ParqxConfig` defines immutable application budgets. The app passes
one instance to its components; native data helpers receive explicit settings.
Configuration validation belongs in unit tests, and budget wiring belongs in
mounted integration tests.

`data.duckdb` provides shared connection setup and bounded Arrow
previews, including private batch budgeting and compaction helpers.
`data.metadata` reads the stored Parquet footer for the Metadata dialog
and CLI independently of the browsing schema. It treats the inspected path as
a literal file so its size and footer agree. `data.schema` reconstructs the
original path segments from child counts in file order. `data.row_groups`
matches chunks to schema leaves by ordinal and reads their recorded bounds,
null counts and codecs. Check group isolation, missing statistics, decimal
scale and fractional times here. DuckDB supplies the Iris bounds, including
`variety`. Check stored floating-point infinities separately from missing
bounds. The reader recovers wide decimals and temporal bounds that DuckDB
cannot represent from the compact footer. If a timestamp conversion aborts
the query, DuckDB retries on a temporary copy of the footer with placeholder
timestamps. Verify the original file stays unchanged, the report uses its
stored timestamps and other columns keep one-sided bounds.
`data.key_value` preserves ordered, repeated entries. DuckDB reports both
absent and empty values as empty bytes, so the reader checks field presence
in the compact Parquet footer when necessary. Verify footer values and
unreadable data pages at this boundary.

The mounted source tests use events to
hold a footer read while dismissing Metadata, switching files or replacing the
source. Browsing and inspection have separate pools, each bounded by
`source_workers`. Verify that a dismissed inspection can finish without
blocking uncached rows or changing the next dialog. Metadata lists render
visible rows only. Opening an item formats the selection in the inspection
pool, then uses the same incremental `ScalarReader` as the value sidebar.
Verify navigation while formatting or indexing is paused and check
that returning to a list restores its position. Cover live filtering at
80 × 24 with the input focused. Verify that ancestor rows remain visible
and the original scroll position returns after clearing a filter.
For JSON, check the ordered schema, per-group statistics and key-value
entries through the CLI with `orjson.loads`. Check stdout, stderr and status
separately, including mixed batches and invalid configuration. Distribution
checks run both installed CLI entry points.
`data.parquet` reads file metadata and browsing windows through DuckDB;
each request owns a short-lived connection. Browsing, SQL and metadata must
open the same literal file even when its name contains glob characters
and a sibling file matches the pattern.
`parqx.query.execute_query` owns SQL execution, timing, source issues and errors
on the same shared primitives. Loaded results remain native `pa.Table` objects.
`PageCache` only holds source
metadata and bounded `DataPage` windows. `ArrowTable.replace_data` accepts either
kind and resets navigation and rendering when data changes. Keep paging order,
type conversions, budgets and resource cleanup tests at
these boundaries; distribution checks exercise both browsing and SQL.

`SourcePane` waits for source metadata, then displays the paged table. Each
source tab owns a `SourceReadSchedule`. Test read priority, debounce ordering
and stale delivery through the schedule with the current browse root and data
identity. Use mounted tests for Textual timer and executor wiring, selection
delivery and cache release on unmount. The app owns source metadata loading and
the catalog. Test metadata read sharing, failure replay, and startup failure in
the catalog. Its SQL snapshot still includes a ready source while a reopened
tab waits for metadata.
`QueryWorkspace` owns its SQL draft and current result. A run request captures
the submitting workspace and its draft so an edit or tab switch during message
delivery cannot redirect the query or change the submitted SQL.
The session's `QueryDelivery` owns one Textual thread worker and delivers its
outcome to the submitting workspace on the UI thread. The worker holds a weak
reference to the pending submission so shutdown can release an undelivered
Arrow preview even as the native call finishes. The draft stays read-only and
its workspace cannot close until delivery. Other workspaces and source views
remain usable. Completion preserves the active tab and focus.
Native reads finish naturally after UI exit, with no interrupt or shutdown
deadline. Cover these ownership and lifecycle boundaries in integration
tests, using events to coordinate native reads.

`tui.values.document` indexes direct-child positions and wrapped UTF-8 text in
batches bounded by source bytes and visual rows. Oversized combining
sequences continue across visual rows without truncating the raw Unicode; terminal
controls are displayed as visible escapes. Binary rows are addressed directly in
the retained Arrow buffer. Only
compact offsets and the current decoded text page are retained; no formatted
history or child widgets are allocated for every value. Check complete content,
Unicode boundaries and allocation bounds here. `ValueChildren` and `ScalarReader`
use Textual's line rendering API for the visible viewport. Test the highlighted
child and scroll offset together through `ValueChildren` as field indexing
advances or the width changes. The browser retains reading positions for its
browse path, while cancellable index workers pause when hidden and reject
results for replaced documents. Exercise those lifecycles
through the real app, delaying `index_document` with events when a race matters.

The compatibility matrix covers Linux on Python 3.12 and 3.13, plus macOS and
Windows on Python 3.12. Detailed UI scenarios run once; the other jobs run
`uv run --locked poe core`. This checks operating-system and
Python-version compatibility without repeating the full UI suite for every pair.

For focused work, run `uv run pytest -q tests/unit` or
`uv run pytest -q tests/integration`. Add `--durations=15` to inspect expensive
scenarios. Use `uv run --locked poe package` to repeat the
isolated distribution checks.

Test modules must not import other test modules. Each UI test owns its application and uses
observable-state waits. Coordinate background races with events, release them in
`finally` blocks, and avoid fixed sleeps. Combine closely related assertions in a
single user journey, but keep independent failure modes in separate tests.

Add a regression at the layer that owns the behavior. Data-type and budget
boundaries belong in unit tests; an integration test should verify the UI wiring
without repeating the same input matrix. Retired shortcuts, old layout details
and historical internal names do not need permanent negative tests.
