# Parqx

[![PyPI version](https://img.shields.io/pypi/v/parqx)](https://pypi.org/project/parqx/)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue)](https://pypi.org/project/parqx/#requires)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](https://opensource.org/licenses/MIT)

Parqx is a lightweight terminal UI for inspecting Apache Parquet files.

![Parqx screenshot](https://github.com/user-attachments/assets/ff7d1f08-1f64-4f9d-a22f-c171f8bbf20a)

## Installation

Parqx requires Python 3.12 or newer.

```bash
pip install parqx
```

## Usage

Open a Parquet file:

```bash
parqx data/weather.parquet
```

Open several files at once:

```bash
parqx users.parquet orders.parquet
parqx data/*.parquet
```

### Inspect file metadata

Press `m` in a source table or its value sidebar to see the file size, row count,
top-level column count, row group count and writer. Press `Esc` to return to the
same place. No row selection is needed, even for an empty file.

Use `←` and `→` to switch sections. **Schema** shows the original Parquet
field names, nested groups, physical types, logical annotations and repetition.
Use `↑`, `↓`, `PageUp`, `PageDown`, `Home` and `End` to navigate. Press
`Enter` on a field to read its full path and types. `Backspace` returns to the
same position in the list.

**Row Groups** lists each zero-based group number, row count, compressed size
and compression codec. The size includes all compressed column chunks in the
group. `Mixed` means the chunks use different codecs. Press `Enter` for
**Column Statistics** in the selected group. Each leaf column shows the
recorded bounds and null count. A dash (`—`) marks a missing statistic and
`0` means the writer recorded zero. Press `Enter` again for the complete path,
types and codec. `Backspace` returns one level and `Esc` closes Metadata.

**Key-Value** previews file metadata in its original order, including duplicate
keys and entries added by the writer. Press `Enter` to read a complete entry.
An ellipsis marks a shortened preview. Empty text appears as `""`, a missing
value as `—`, and binary keys or values as `binary 0x` followed by hex digits.
The `text` prefix distinguishes literal strings that resemble these markers.

Press `/` in Schema or Column Statistics to filter by field name, or in
Key-Value to filter by key. Matching ignores case. Schema keeps the parents of
matching fields visible. Use `↑` and `↓` to select a match and `Enter` to
open it. `Backspace` in a detail returns to the matches. In the filter,
`←`, `→` and `Backspace` edit the text, and `Esc` restores the original list
and position. Press `Esc` again to close Metadata.

You can close Metadata while it loads. If a read fails, press `Esc` and then
`m` to try again. If the file has changed, close its tab and reopen it from
Sources to inspect the new version.

To print the same information from the shell, run

```bash
parqx metadata data/iris.parquet
parqx metadata users.parquet orders.parquet
parqx metadata --full users.parquet
parqx metadata -o json users.parquet orders.parquet > metadata.json
```

The report reads the Parquet footer without scanning rows. It uses table output
by default (`-o table` or `--output table`). Use `--full` for column statistics
in each row group and complete key-value entries. Pass `--config`,
`--memory-limit` or `--threads` after `metadata` to override the session settings.

`-o json` (or `--output json`) writes one complete array, even for a single file.
`--full` has no effect on JSON. Each object includes the supplied path, file
size in bytes, counts, writer, schema, row groups with column statistics and
ordered key-value entries. Field paths are arrays of names, so a literal dot
stays in its original segment. Bounds are strings to preserve decimal scale
and fractional time precision. Floating-point infinities appear as
`"-Infinity"` and `"+Infinity"`. When a date or timestamp cannot be displayed
as a calendar value, its bound is the signed count since the Unix epoch,
in days for dates or in the timestamp unit shown in the schema.
Missing statistics are `null`. Non-UTF-8 keys and values use an object such
as `{"hex":"00ff"}`. UTF-8 text stays a string.

Each distinct file gets one report, in input order, titled with the first path
you supplied. If a file fails, Parqx writes its path and the reason to stderr
and continues with the remaining files. The exit code is 0 for success, 1 for
any read failure or 2 for invalid arguments or configuration. In JSON mode,
only successful files appear in the array. If every file fails, stdout contains
`[]`. Invalid arguments or configuration leave stdout empty.

To open a file named `metadata` in the viewer, use `parqx ./metadata`.

## Keyboard control

### Navigation

| Key                   | Action                          |
| --------------------- | ------------------------------- |
| `↑` / `↓`             | Move the cursor up or down      |
| `←` / `→`             | Move the cursor left or right   |
| `pageUp` / `pageDown` | Move one page up or down        |
| `home`                | Move to the leftmost column     |
| `end`                 | Move to the rightmost column    |
| `ctrl+home`           | Move to the first row           |
| `ctrl+end`            | Move to the last row            |
| `enter`               | Inspect the current cell or row |
| `ctrl+w`              | Close the current tab           |

### Table View

These display shortcuts apply while a table has focus.

| Key | Action                                         |
| --- | ---------------------------------------------- |
| `h` | Toggle the column header row                   |
| `i` | Toggle the row-index column                    |
| `z` | Toggle zebra striping                          |
| `c` | Cycle cursor type (cell → row → column → none) |
| `v` | Show or hide the selected value sidebar        |
| `y` | Copy the full cell value (requires OSC 52)     |
| `/` | Find a column by name                          |

Copy supports scalars and hex-encoded binary up to 1 MiB of UTF-8 text. Terminals may allow less.

### Value browser

Press `tab` from the table to focus the open sidebar.

| Key                   | Action                               |
| --------------------- | ------------------------------------ |
| `↑` / `↓`             | Select the previous or next item     |
| `home` / `end`        | Select the first or last item        |
| `pageUp` / `pageDown` | Move one page up or down             |
| `enter`               | Open the selected item               |
| `backspace`           | Return to the parent (table at root) |
| `esc`                 | Return focus to the table            |

## License

Parqx is licensed under the MIT License. See [LICENSE](LICENSE) for details.

This project includes code derived from Textual; see [NOTICE](NOTICE).
