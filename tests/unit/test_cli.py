"""CLI argument forwarding and exit status; application behavior lives elsewhere."""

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
from tests.helpers import assert_iris_overview

runner = CliRunner()


@pytest.fixture(autouse=True)
def isolated_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path / "user"))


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
    assert_iris_overview(report)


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
    assert "Rows 1" in " ".join(result.stdout.split())


def test_metadata_reports_a_read_failure_on_stderr() -> None:
    path = Path("broken.parquet")
    path.write_bytes(b"broken")
    result = runner.invoke(app, ["metadata", str(path)])
    assert result.exit_code == 1
    assert result.stdout == ""
    assert str(path) in result.stderr
    assert "cannot read" in result.stderr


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
