"""CLI entrypoint for Parqx."""

import sys
from collections.abc import Sequence
from importlib import metadata
from pathlib import Path
from typing import Annotated, Any, Literal

import duckdb
import typer
from rich.console import Console
from rich.text import Text
from typer.core import TyperCommand

from parqx.config import ParqxConfig, load_config
from parqx.data.metadata import read_overview
from parqx.logger import setup_logging
from parqx.metadata_report import overview_table
from parqx.tui.app import Parqx
from parqx.tui.cell_formatter import escape_controls

app = typer.Typer(help="Parqx: A TUI Parquet inspector.")
metadata_app = typer.Typer(add_completion=False)

ConfigOption = Annotated[
    Path | None, typer.Option("--config", help="Use this TOML file for the session.")
]
MemoryOption = Annotated[
    str | None, typer.Option(help="DuckDB memory limit per connection (e.g. 256MB).")
]
ThreadsOption = Annotated[
    int | None, typer.Option(min=1, help="DuckDB threads per connection.")
]


class ParqxCommand(TyperCommand):
    """Dispatch before Typer normalizes paths such as ./metadata."""

    def main(
        self,
        args: Sequence[str] | None = None,
        prog_name: str | None = None,
        *rest: Any,
        **extra: Any,
    ) -> Any:
        """Reserve only the literal first argument for the report command."""
        argv = sys.argv[1:] if args is None else args
        if argv and argv[0] == "metadata":
            return metadata_app(
                argv[1:], f"{prog_name or 'parqx'} metadata", *rest, **extra
            )
        return super().main(args, prog_name, *rest, **extra)


def _settings(
    config: Path | None,
    *,
    memory_limit: str | None,
    threads: int | None,
    preview_rows: int | None = None,
    preview_bytes: int | None = None,
) -> ParqxConfig:
    try:
        return load_config(
            config,
            preview_rows=preview_rows,
            preview_bytes=preview_bytes,
            memory_limit=memory_limit,
            threads=threads,
        )
    except (ValueError, OSError) as exc:
        typer.echo(f"parqx: {exc}", err=True)
        raise typer.Exit(code=2) from exc


@metadata_app.command()
def report(
    path: Annotated[
        str, typer.Argument(metavar="PATH", help="Parquet file to inspect.")
    ],
    output: Annotated[
        Literal["table"], typer.Option("--output", "-o", help="Report format.")
    ] = "table",
    full: Annotated[
        bool, typer.Option("--full", help="Show the full report (currently Overview).")
    ] = False,
    config: ConfigOption = None,
    memory_limit: MemoryOption = None,
    threads: ThreadsOption = None,
) -> None:
    """Print a Parquet file's stored metadata without opening the TUI."""
    # Both table modes contain the same Overview section.
    _ = output, full
    settings = _settings(config, memory_limit=memory_limit, threads=threads)
    try:
        overview = read_overview(
            Path(path), memory_limit=settings.memory_limit, threads=settings.threads
        )
    except (OSError, ValueError, duckdb.Error) as exc:
        typer.echo(escape_controls(f"parqx: cannot read {path}: {exc}"), err=True)
        raise typer.Exit(code=1) from exc
    console = Console()
    console.print(Text(f"Metadata · {escape_controls(path)}", style="bold"))
    console.print(overview_table(overview))


def version_callback(value: bool) -> None:
    """Parqx version callback."""
    if value:
        print(f"parqx {metadata.version('parqx')}")
        raise typer.Exit()


@app.command(
    cls=ParqxCommand,
    epilog="Run parqx metadata PATH for a noninteractive file overview.",
)
def main(
    paths: Annotated[list[Path], typer.Argument(help="Parquet files to inspect.")],
    config: ConfigOption = None,
    preview_rows: Annotated[
        int | None, typer.Option(min=1, help="Maximum rows retained per SQL preview.")
    ] = None,
    preview_bytes: Annotated[
        int | None, typer.Option(min=1, help="Retained byte budget per SQL preview.")
    ] = None,
    memory_limit: MemoryOption = None,
    threads: ThreadsOption = None,
    verbose: Annotated[
        int,
        typer.Option(
            "--verbose",
            "-v",
            count=True,
            help="Enable verbose logging (or `-vv` for more verbose output).",
            max=2,
        ),
    ] = 0,
    version: Annotated[
        bool | None,
        typer.Option(
            "--version",
            callback=version_callback,
            is_eager=True,
            help="Show the version and exit.",
        ),
    ] = None,
) -> None:
    """Parqx: A TUI Parquet inspector."""
    _ = version

    settings = _settings(
        config,
        preview_rows=preview_rows,
        preview_bytes=preview_bytes,
        memory_limit=memory_limit,
        threads=threads,
    )
    setup_logging(verbose)
    parqx = Parqx(paths=paths, config=settings)
    parqx.run()

    load_errors = parqx.load_errors
    for issue in load_errors:
        typer.echo(f"parqx: cannot read {issue}", err=True)
    return_code = parqx.return_code or int(bool(load_errors))
    if return_code:
        raise typer.Exit(code=return_code)
