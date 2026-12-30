"""CLI entrypoint for Parqx."""

import sys
from collections.abc import Sequence
from importlib import metadata
from pathlib import Path
from typing import Annotated, Any, Literal

import duckdb
import typer
from rich.console import Console
from typer.core import TyperGroup

from parqx.catalog import distinct_files
from parqx.config import ParqxConfig, load_config
from parqx.data.metadata import read_metadata
from parqx.logger import setup_logging
from parqx.metadata_json import encode_report
from parqx.metadata_report import print_report
from parqx.tui.app import Parqx
from parqx.tui.cell_formatter import escape_controls

ConfigOption = Annotated[
    Path | None, typer.Option("--config", help="Use this TOML file for the session.")
]
MemoryOption = Annotated[
    str | None, typer.Option(help="DuckDB memory limit per connection (e.g. 256MB).")
]
ThreadsOption = Annotated[
    int | None, typer.Option(min=1, help="DuckDB threads per connection.")
]


class ParqxGroup(TyperGroup):
    """Keep bare file arguments alongside named subcommands."""

    allow_interspersed_args = True

    def main(
        self,
        args: Sequence[str] | None = None,
        prog_name: str | None = None,
        *rest: Any,
        **extra: Any,
    ) -> Any:
        """Dispatch before the viewer's variadic paths consume the command name."""
        argv = sys.argv[1:] if args is None else args
        if argv and (command := self.commands.get(argv[0])) is not None:
            return command.main(
                argv[1:], f"{prog_name or self.name} {argv[0]}", *rest, **extra
            )
        return super().main(args, prog_name, *rest, **extra)


app = typer.Typer(
    name="parqx",
    cls=ParqxGroup,
    invoke_without_command=True,
    subcommand_metavar="| COMMAND [ARGS]...",
)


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


@app.command("metadata", short_help="Print metadata for one or more Parquet files.")
def report(
    paths: Annotated[list[str], typer.Argument(help="Parquet files to inspect.")],
    output: Annotated[
        Literal["table", "json"],
        typer.Option("--output", "-o", help="Table or complete JSON array."),
    ] = "table",
    full: Annotated[
        bool,
        typer.Option(
            "--full", help="Include column statistics and complete key-value entries."
        ),
    ] = False,
    config: ConfigOption = None,
    memory_limit: MemoryOption = None,
    threads: ThreadsOption = None,
) -> None:
    """Print stored metadata for each distinct file in input order."""
    settings = _settings(config, memory_limit=memory_limit, threads=threads)
    console = Console() if output == "table" else None
    if console is None:
        typer.echo(b"[", nl=False)
    first = True
    failed = False
    for source in distinct_files(paths, require_existing=True):
        try:
            if source.error is not None:
                raise OSError(source.error)
            metadata_report = read_metadata(
                source.resolved,
                memory_limit=settings.memory_limit,
                threads=settings.threads,
            )
        except (OSError, ValueError, duckdb.Error) as exc:
            reason = str(exc) or type(exc).__name__
            typer.echo(
                escape_controls(f"parqx: cannot read {source.supplied}: {reason}"),
                err=True,
            )
            failed = True
            continue
        if console is None:
            encoded = encode_report(source.supplied, metadata_report)
            if not first:
                typer.echo(b",", nl=False)
            typer.echo(encoded, nl=False)
        else:
            if not first:
                console.print()
            print_report(console, source.supplied, metadata_report, full=full)
        first = False
    if console is None:
        typer.echo(b"]")
    if failed:
        raise typer.Exit(code=1)


def version_callback(value: bool) -> None:
    """Parqx version callback."""
    if value:
        print(f"parqx {metadata.version('parqx')}")
        raise typer.Exit()


@app.callback()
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
