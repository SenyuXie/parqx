"""Machine-readable metadata through the public CLI, including batch errors."""

from pathlib import Path

import orjson
import pytest
from typer.testing import CliRunner

from parqx.cli import app

pytestmark = pytest.mark.usefixtures("isolated_config")
runner = CliRunner()


def test_json_has_one_complete_report_even_without_full(iris_parquet: Path) -> None:
    path = str(iris_parquet)
    default = runner.invoke(app, ["metadata", "-o", "json", path])
    full = runner.invoke(app, ["metadata", path, "--full", "--output", "json"])
    assert default.exit_code == full.exit_code == 0, default.output
    assert default.stderr == full.stderr == ""
    assert default.stdout_bytes == full.stdout_bytes
    [report] = orjson.loads(default.stdout_bytes)
    schema = report.pop("schema")
    [group] = report.pop("row_groups")
    assert report == {
        "file": path,
        "file_size_bytes": 2446,
        "num_rows": 150,
        "num_columns": 5,
        "num_row_groups": 1,
        "created_by": "DuckDB",
        "key_value_metadata": [],
    }
    columns = group.pop("columns")
    assert group == {
        "id": 0,
        "num_rows": 150,
        "compressed_size_bytes": 1885,
        "compression": "SNAPPY",
    }
    paths = [
        ["sepal.length"],
        ["sepal.width"],
        ["petal.length"],
        ["petal.width"],
        ["variety"],
    ]
    assert [node["path"] for node in schema] == paths
    assert [column["path"] for column in columns] == paths
    assert schema[0] == {
        "path": ["sepal.length"],
        "physical_type": "DOUBLE",
        "logical_type": None,
        "repetition": "OPTIONAL",
    }
    assert columns[0] == {
        "path": ["sepal.length"],
        "physical_type": "DOUBLE",
        "logical_type": None,
        "compression": "SNAPPY",
        "statistics": {"min": "4.3", "max": "7.9", "null_count": 0},
    }
    assert columns[-1]["statistics"] == {
        "min": "Setosa",
        "max": "Virginica",
        "null_count": 0,
    }


def test_json_retains_primitive_types_and_distinct_path_segments(
    statistics_parquet: Path,
) -> None:
    result = runner.invoke(app, ["metadata", "-o", "json", statistics_parquet.name])
    assert result.exit_code == 0, result.output
    [report] = orjson.loads(result.stdout_bytes)
    schema = report["schema"]
    assert schema[-2] == {
        "path": ["sepal"],
        "physical_type": None,
        "logical_type": None,
        "repetition": "OPTIONAL",
    }
    columns = report["row_groups"][0]["columns"]
    assert [column["path"] for column in columns[-2:]] == [
        ["sepal.length"],
        ["sepal", "length"],
    ]
    assert columns[0]["statistics"] == {"min": None, "max": None, "null_count": 0}
    assert columns[1]["statistics"] == {"min": None, "max": None, "null_count": None}
    assert columns[2]["statistics"] == {"min": "12.00", "max": "12.00", "null_count": 0}
    assert columns[3]["statistics"]["min"] == "03:25:45.123456789"
    assert columns[4]["statistics"]["max"] == "1970-01-01 03:25:45.123456789"


def test_json_preserves_ordered_entries_and_complete_values(
    entries_parquet: Path,
) -> None:
    result = runner.invoke(
        app, ["metadata", "--output", "json", entries_parquet.name], color=True
    )
    assert result.exit_code == 0, result.output
    assert b"\x1b" not in result.stdout_bytes
    [report] = orjson.loads(result.stdout_bytes)
    entries = report["key_value_metadata"]
    assert entries[:7] == [
        {"key": "tag", "value": "first"},
        {"key": "tag", "value": "second"},
        {"key": "empty", "value": ""},
        {"key": "missing", "value": None},
        {"key": "00ff", "value": "00ff"},
        {"key": {"hex": "00ff"}, "value": {"hex": "00ff"}},
        {"key": "json", "value": '{"count": 2}'},
    ]
    assert (
        entries[-2]["value"]
        == "[bold]你好[/bold]\n\x1b[31m" + "Ω" * 2500 + "\nEND OF NOTES"
    )
    assert entries[-1]["key"] == "ARROW:schema"


@pytest.mark.parametrize("missing", [False, True])
def test_json_batch_retains_first_path_and_success_order(
    small_parquet: Path, grouped_parquet: Path, missing: bool
) -> None:
    first = f"./{small_parquet.name}"
    paths = [first, str(small_parquet), grouped_parquet.name]
    if missing:
        paths.insert(1, "missing.parquet")
    result = runner.invoke(app, ["metadata", "-o", "json", *paths])
    assert result.exit_code == int(missing), result.output
    if missing:
        assert "cannot read missing.parquet:" in result.stderr
    else:
        assert result.stderr == ""
    reports = orjson.loads(result.stdout_bytes)
    assert [report["file"] for report in reports] == [first, grouped_parquet.name]
    groups = reports[1]["row_groups"]
    assert [group["id"] for group in groups] == list(range(6))
    assert groups[5]["compression"] == "Mixed"
    columns = groups[5]["columns"]
    assert [chunk["compression"] for chunk in columns] == ["SNAPPY", "GZIP"]
    assert columns[0]["statistics"] == {"min": "85", "max": "99", "null_count": 0}


def test_json_all_files_fail_with_an_empty_array() -> None:
    Path("broken.parquet").write_bytes(b"not a footer")
    result = runner.invoke(
        app, ["metadata", "-o", "json", "missing.parquet", "broken.parquet"]
    )
    assert result.exit_code == 1
    assert result.stdout.strip() == "[]"
    assert "cannot read missing.parquet:" in result.stderr
    assert "cannot read broken.parquet:" in result.stderr


@pytest.mark.parametrize(
    "args", [[], ["--threads", "0", "file"], ["--config", "bad.toml", "file"]]
)
def test_json_usage_errors_leave_stdout_empty(args: list[str]) -> None:
    Path("bad.toml").write_text("[duckdb]\nthreads = 0", encoding="utf-8")
    result = runner.invoke(app, ["metadata", "-o", "json", *args])
    assert result.exit_code == 2
    assert result.stdout == ""
    assert result.stderr
