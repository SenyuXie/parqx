"""CLI argument forwarding and exit status; application behavior lives elsewhere."""

import os
from pathlib import Path
from unittest.mock import patch

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from click import unstyle
from typer.testing import CliRunner

from parqx.catalog import SourceCatalog, SourceIssue
from parqx.cli import app
from parqx.config import ParqxConfig
from tests.helpers import assert_iris_overview, assert_iris_statistics

pytestmark = pytest.mark.usefixtures("isolated_config")
runner = CliRunner()


@pytest.mark.parametrize("option", ["--version", "--help"])
def test_information_flags_exit_without_starting_app(option: str) -> None:
    Path("parqx.toml").write_text("invalid TOML", encoding="utf-8")
    with patch("parqx.cli.Parqx") as app_class:
        result = runner.invoke(app, [option])
    assert result.exit_code == 0
    app_class.assert_not_called()
    output = unstyle(result.stdout)
    if option == "--help":
        usage, _, commands = output.partition("Commands")
        assert "PATHS..." in usage
        assert "--preview-rows" in usage
        assert "metadata" in commands
    else:
        assert output.startswith("parqx ")


def test_paths_are_forwarded_in_order(tmp_path: Path) -> None:
    paths = [tmp_path / "second.parquet", tmp_path / "first.parquet"]
    with patch("parqx.cli.Parqx") as app_class, patch("parqx.cli.setup_logging"):
        app_class.return_value.load_errors = ()
        app_class.return_value.return_code = 0
        result = runner.invoke(app, [str(path) for path in paths])
    assert result.exit_code == 0
    app_class.assert_called_once_with(paths=paths, config=ParqxConfig())
    app_class.return_value.run.assert_called_once_with()


@pytest.mark.parametrize(
    "options", [[], ["-o", "table"], ["--output", "table", "--full"]]
)
def test_metadata_prints_the_stored_overview_without_starting_the_app(
    iris_parquet: Path, options: list[str]
) -> None:
    with patch("parqx.cli.Parqx") as app_class:
        result = runner.invoke(app, ["metadata", *options, str(iris_parquet)])
    app_class.assert_not_called()
    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    report = " ".join(unstyle(result.stdout).split())
    assert "iris.parquet" in report
    assert "Overview" in report
    assert_iris_overview(report)
    assert "Row Groups" in report
    assert "0 150 1.84 KiB (1,885 B) SNAPPY" in report
    assert "No key-value metadata." in report
    if "--full" in options:
        assert "Column Statistics" in report
        assert_iris_statistics(report)
    else:
        assert "Column Statistics" not in report
        assert "Virginica" not in report


def test_full_report_shows_only_recorded_statistics(statistics_parquet: Path) -> None:
    result = runner.invoke(app, ["metadata", "--full", statistics_parquet.name])
    assert result.exit_code == 0, result.output
    section = " ".join(result.stdout.partition("Column Statistics")[2].split())
    assert "unbounded — — 0" in section
    assert "omitted — — —" in section
    assert "amount 12.00 12.00 0" in section


def test_full_report_preserves_line_breaks_in_column_bounds() -> None:
    path = Path("multiline.parquet")
    pq.write_table(pa.table({"note": ["a\n[bold]b", "z\r\nx\x1b[31m"]}), path)
    result = runner.invoke(app, ["metadata", "--full", str(path)])
    assert result.exit_code == 0, result.output
    section = result.stdout.partition("Column Statistics")[2]
    lines = [line.split() for line in section.splitlines()]
    row = next(i for i, cells in enumerate(lines) if cells[:1] == ["note"])
    assert lines[row][1:3] == ["a", "z"]
    assert lines[row + 1] == ["[bold]b", r"x\x1b[31m"]


def test_full_report_preserves_spaces_in_wrapped_fields_and_bounds() -> None:
    path = Path("spaces.parquet")
    field = "A" + " " * 100 + "Z"
    lower = "B" + " " * 100 + "X"
    upper = "C" + " " * 100 + "Y"
    pq.write_table(pa.table({field: [lower, upper]}), path)
    result = runner.invoke(
        app, ["metadata", "--full", str(path)], env={"COLUMNS": "80"}
    )
    assert result.exit_code == 0, result.output

    def cell(section: str, heading: str, following: str) -> str:
        # Join the wrapped lines, excluding the two spaces between columns.
        header, *rows = section.strip().splitlines()
        start = header.index(heading)
        stop = header.index(following) - 2
        return "".join(row[start:stop] for row in rows).rstrip()

    report = unstyle(result.stdout)
    schema = report.partition("Schema")[2].partition("Row Groups")[0]
    stats = report.partition("Column Statistics · Row Group 0")[2].partition(
        "Key-Value"
    )[0]
    assert cell(schema, "Field", "Physical") == field
    assert cell(stats, "Field path", "Min") == field
    assert cell(stats, "Min", "Max") == lower
    assert cell(stats, "Max", "Null Count") == upper


def test_metadata_previews_ordered_entries_on_one_line(entries_parquet: Path) -> None:
    result = runner.invoke(app, ["metadata", entries_parquet.name])
    assert result.exit_code == 0, result.output
    section = result.stdout.partition("Key-Value")[2]
    rows = [" ".join(line.split()) for line in section.splitlines() if line.strip()]
    assert rows[1:8] == [
        "tag first",
        "tag second",
        'empty ""',
        "missing —",
        "00ff 00ff",
        "binary 0x00ff binary 0x00ff",
        'json {"count": 2}',
    ]
    assert rows[-2].startswith(r"notes [bold]你好[/bold]\n\x1b[31m")
    assert rows[-2].endswith("…")
    assert rows[-1].startswith("ARROW:schema ")
    assert "END OF NOTES" not in section


def test_full_metadata_wraps_complete_entries_as_literal_text(
    entries_parquet: Path,
) -> None:
    result = runner.invoke(app, ["metadata", entries_parquet.name, "--full"])
    assert result.exit_code == 0, result.output
    section = result.stdout.partition("Key-Value")[2]
    assert any(
        line.rstrip().endswith("[bold]你好[/bold]") for line in section.splitlines()
    )
    assert r"\x1b[31m" in section
    assert section.count("Ω") == 2500
    assert "END OF NOTES" in section
    assert "…" not in section
    assert 'json {"count": 2}' in " ".join(section.split())
    assert "binary 0x00ff binary 0x00ff" in " ".join(section.split())


def test_full_metadata_preserves_whitespace_and_literal_markers() -> None:
    path = Path("literal.parquet")
    literal = '{"value":"a' + " " * 101 + 'b"}'
    pq.write_table(
        pa.table(
            {"n": [1]},
            metadata={"dash": "—", "quoted": '"—"', "quotes": '""', "literal": literal},
        ),
        path,
    )
    result = runner.invoke(app, ["metadata", "--full", str(path)])
    assert result.exit_code == 0, result.output
    section = result.stdout.partition("Key-Value")[2]
    lines = section.strip().splitlines()
    start = lines[0].index("Value")
    assert [line[start:].rstrip() for line in lines[1:4]] == [
        "text —",
        '"—"',
        'text ""',
    ]
    assert literal in "".join(line[start:] for line in lines[4:])


@pytest.mark.parametrize("options", [[], ["--full"]])
def test_metadata_reports_all_mixed_groups(
    grouped_parquet: Path, options: list[str]
) -> None:
    result = runner.invoke(app, ["metadata", grouped_parquet.name, *options])
    assert result.exit_code == 0, result.output
    groups = [line.split() for line in result.stdout.splitlines() if "Mixed" in line]
    assert [row[:2] for row in groups] == [
        [str(i), count] for i, count in enumerate(["17"] * 5 + ["15"])
    ]
    if "--full" in options:
        last = result.stdout.partition("Column Statistics · Row Group 5")[2]
        report = " ".join(last.split())
        assert "n 85 99 0 SNAPPY" in report
        assert "name row-85 row-99 0 GZIP" in report


@pytest.mark.parametrize("args", [["metadata"], ["metadata", "-o", "csv", "file"]])
def test_invalid_metadata_arguments_produce_no_report(args: list[str]) -> None:
    result = runner.invoke(app, args)
    assert result.exit_code == 2
    assert result.stdout == ""
    assert result.stderr


@pytest.mark.parametrize(
    ("options", "limit", "threads"),
    [
        ([], "96MB", 3),
        (["--config", "team.toml"], "48MB", 2),
        (
            ["--config", "team.toml", "--memory-limit", "64MB", "--threads", "1"],
            "64MB",
            1,
        ),
    ],
)
def test_metadata_resolves_duckdb_limits(
    iris_parquet: Path, options: list[str], limit: str, threads: int
) -> None:
    Path("parqx.toml").write_text('[duckdb]\nmemory_limit="96MB"\nthreads=3')
    Path("team.toml").write_text('[duckdb]\nmemory_limit="48MB"')
    with patch("duckdb.connect", wraps=duckdb.connect) as connect:
        result = runner.invoke(app, ["metadata", str(iris_parquet), *options])
    assert result.exit_code == 0, result.output
    assert "Overview" in result.stdout
    settings = connect.call_args.kwargs["config"]
    assert (settings["memory_limit"], settings["threads"]) == (limit, threads)


def test_metadata_help_skips_invalid_config_but_report_rejects_it(
    iris_parquet: Path,
) -> None:
    Path("parqx.toml").write_text("[duckdb]\nthreads = 0")
    with patch("parqx.cli.Parqx") as app_class:
        help_result = runner.invoke(app, ["metadata", "--help"])
        result = runner.invoke(app, ["metadata", str(iris_parquet)])
    app_class.assert_not_called()
    assert help_result.exit_code == 0
    assert "--full" in unstyle(help_result.stdout)
    assert result.exit_code == 2
    assert result.stdout == ""
    assert "duckdb.threads" in result.stderr


def test_metadata_can_inspect_decimal_precision_unsupported_by_browsing() -> None:
    path = Path("decimal.parquet")
    pq.write_table(
        pa.table({"large": pa.array([None], type=pa.decimal256(50, 2))}), path
    )
    result = runner.invoke(app, ["metadata", str(path)])
    assert result.exit_code == 0, result.output
    report = " ".join(result.stdout.split())
    assert "Rows 1" in report
    assert "large FIXED_LEN_BYTE_ARRAY DECIMAL(50, 2) OPTIONAL" in report


def test_metadata_report_indents_the_original_schema(empty_parquet: Path) -> None:
    result = runner.invoke(app, ["metadata", empty_parquet.name, "--full"])
    assert result.exit_code == 0, result.output
    schema = result.stdout.partition("Schema")[2]
    assert "profile — — OPTIONAL" in " ".join(schema.split())
    assert "\n  name " in schema
    assert "\n  active " in schema
    assert "\nnote " in schema


def test_metadata_all_failures_go_to_stderr() -> None:
    path = Path("broken.parquet")
    path.write_bytes(b"broken")
    result = runner.invoke(app, ["metadata", str(path), "./missing", "missing"])
    assert result.exit_code == 1
    assert result.stdout == ""
    assert str(path) in result.stderr
    assert "cannot read ./missing:" in result.stderr
    assert result.stderr.count("cannot read") == 2


@pytest.mark.parametrize(
    "spelling", ["missing/../{name}", "{name}/../{name}", "{name}/"]
)
def test_metadata_invalid_path_does_not_hide_a_valid_file(
    small_parquet: Path, spelling: str
) -> None:
    name = small_parquet.name
    invalid = spelling.format(name=name)
    if os.access(invalid, os.F_OK):
        pytest.skip("The filesystem accepts this spelling")

    result = runner.invoke(app, ["metadata", invalid, name])
    assert result.exit_code == 1, result.output
    assert f"cannot read {invalid}:" in result.stderr
    assert invalid not in result.stdout
    assert f"Metadata · {name}" in result.stdout
    assert result.stdout.count("Overview") == 1


def test_metadata_prints_only_the_first_spelling_of_each_file(
    small_parquet: Path, empty_parquet: Path
) -> None:
    alias = Path("alias.parquet")
    try:
        alias.hardlink_to(small_parquet)
    except OSError:
        pytest.skip("Hard links are unavailable")
    result = runner.invoke(
        app, ["metadata", "./alias.parquet", empty_parquet.name, str(small_parquet)]
    )
    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    assert result.stdout.count("Overview") == 2
    assert "Metadata · ./alias.parquet" in result.stdout
    assert small_parquet.name not in result.stdout


@pytest.mark.parametrize("options", [[], ["--full"]])
def test_metadata_keeps_successes_in_order_across_a_failure(
    small_parquet: Path, empty_parquet: Path, options: list[str]
) -> None:
    first = f"./{small_parquet.name}"
    result = runner.invoke(
        app,
        [
            "metadata",
            *options,
            first,
            "missing.parquet",
            small_parquet.name,
            empty_parquet.name,
        ],
    )
    assert result.exit_code == 1, result.output
    assert "missing.parquet" not in result.stdout
    assert "missing.parquet" in result.stderr
    assert "cannot read" in result.stderr
    assert "Overview" not in result.stderr
    titles = [
        line for line in result.stdout.splitlines() if line.startswith("Metadata ·")
    ]
    assert titles == [f"Metadata · {first}", f"Metadata · {empty_parquet.name}"]
    first_report, second_report = result.stdout.split(titles[1])
    assert "Rows 5" in " ".join(first_report.split())
    assert "Rows 0" in " ".join(second_report.split())


@pytest.mark.parametrize(
    ("args", "paths"),
    [
        (["./metadata"], ["metadata"]),
        (["meta"], ["meta"]),
        (["file", "metadata"], ["file", "metadata"]),
        (["--threads", "2", "metadata"], ["metadata"]),
        (["file", "--threads", "2", "metadata"], ["file", "metadata"]),
    ],
)
def test_only_exact_leading_metadata_selects_the_report(
    args: list[str], paths: list[str]
) -> None:
    with patch("parqx.cli.Parqx") as app_class, patch("parqx.cli.setup_logging"):
        app_class.return_value.load_errors = ()
        app_class.return_value.return_code = 0
        result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert app_class.call_args.kwargs["paths"] == [Path(path) for path in paths]


def test_explicit_budgets_reach_app(tmp_path: Path) -> None:
    path = tmp_path / "source.parquet"
    with patch("parqx.cli.Parqx") as app_class, patch("parqx.cli.setup_logging"):
        app_class.return_value.return_code = 0
        app_class.return_value.load_errors = ()
        result = runner.invoke(
            app,
            [
                "--memory-limit",
                "64MB",
                "--threads",
                "1",
                "--preview-bytes",
                "200",
                str(path),
            ],
        )
    assert result.exit_code == 0, result.output
    app_class.assert_called_once_with(
        paths=[path],
        config=ParqxConfig(memory_limit="64MB", threads=1, preview_bytes=200),
    )


def test_bad_config_exits_before_starting_app(tmp_path: Path) -> None:
    path = tmp_path / "broken.toml"
    path.write_text("[query]\npreview_rows = false\n", encoding="utf-8")
    with patch("parqx.cli.Parqx") as app_class:
        result = runner.invoke(app, ["--config", str(path), "source.parquet"])
    assert result.exit_code == 2
    assert str(path) in result.stderr
    assert "query.preview_rows" in result.stderr
    app_class.assert_not_called()


@pytest.mark.parametrize("return_code", [0, 1, 7])
def test_application_exit_code_is_preserved_without_load_errors(
    tmp_path: Path, return_code: int
) -> None:
    with patch("parqx.cli.Parqx") as app_class, patch("parqx.cli.setup_logging"):
        app_class.return_value.load_errors = ()
        app_class.return_value.return_code = None

        def finish() -> None:
            app_class.return_value.return_code = return_code

        app_class.return_value.run.side_effect = finish
        result = runner.invoke(app, [str(tmp_path / "source.parquet")])
    assert result.exit_code == return_code
    assert result.stderr == ""
    app_class.return_value.run.assert_called_once_with()


@pytest.mark.parametrize(("return_code", "expected_code"), [(0, 1), (1, 1), (7, 7)])
def test_partial_failure_reports_each_path_after_app_finishes(
    tmp_path: Path, return_code: int, expected_code: int
) -> None:
    paths = [
        tmp_path / name for name in ("good.parquet", "missing.parquet", "bad.parquet")
    ]
    catalog = SourceCatalog(paths[1:])
    errors = tuple(SourceIssue(entry.spec, "Cannot read") for entry in catalog.entries)
    with patch("parqx.cli.Parqx") as app_class, patch("parqx.cli.setup_logging"):
        # Errors only become available once the interactive application exits.
        app_class.return_value.load_errors = ()
        app_class.return_value.return_code = None

        def finish() -> None:
            app_class.return_value.load_errors = errors
            app_class.return_value.return_code = return_code

        app_class.return_value.run.side_effect = finish
        result = runner.invoke(app, [str(path) for path in paths])
    assert result.exit_code == expected_code
    assert str(paths[1]) in result.stderr
    assert str(paths[2]) in result.stderr
    assert result.stderr.count("Cannot read") == 2
    app_class.return_value.run.assert_called_once_with()


def test_at_least_one_path_is_required() -> None:
    with patch("parqx.cli.Parqx") as app_class:
        result = runner.invoke(app, [])
    assert result.exit_code == 2
    app_class.assert_not_called()
