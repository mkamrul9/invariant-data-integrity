"""The command line interface.

Exit codes are a promise to scripts and CI pipelines:

    0    every rule holds
    1    at least one rule is violated
    2    the check could not be completed
    130  interrupted with Ctrl-C

Python and Typer both exit with 1 on a crash or on Ctrl-C, which would read as
"your data is wrong". `_reporting_errors` makes sure that never happens.
"""

import errno
import os
import signal
import sys
import traceback
from collections.abc import Iterator
from contextlib import contextmanager
from enum import StrEnum
from importlib import resources
from pathlib import Path
from types import FrameType
from typing import Annotated

import typer
from rich.console import Console

from . import __version__
from .config import (
    DEFAULT_CONFIG_PATH,
    Config,
    DatabaseSettings,
    Rule,
    load_config,
    resolve_database_url,
)
from .engine import DEFAULT_SAMPLE_LIMIT, run_check, validate_rules
from .errors import ConfigError, InvariantError
from .report import (
    EXIT_ERROR,
    error_as_dict,
    exit_code,
    print_result,
    print_round,
    print_validation,
    result_as_dict,
    round_as_dict,
    to_json,
)
from .watch import DEFAULT_INTERVAL_SECONDS
from .watch import watch as watch_rounds

EXIT_INTERRUPTED = 130

app = typer.Typer(
    help="Check that your PostgreSQL data obeys your business rules.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)


class OutputFormat(StrEnum):
    TEXT = "text"
    JSON = "json"


ConfigOption = Annotated[Path, typer.Option("--config", "-c", help="The rules file.")]
DatabaseOption = Annotated[
    str | None,
    typer.Option(
        "--database-url",
        "-d",
        help="PostgreSQL URL. Default: database.url in the rules file, "
        "then the DATABASE_URL environment variable.",
        show_default=False,
    ),
]
RuleOption = Annotated[
    list[str] | None,
    typer.Option(
        "--rule",
        "-r",
        help="Check only this rule. Can be repeated.",
        show_default=False,
    ),
]
FormatOption = Annotated[OutputFormat, typer.Option("--format", "-f")]
SamplesOption = Annotated[
    int, typer.Option(min=0, max=1000, help="Violating rows to show per rule.")
]


def _show_version(requested: bool) -> None:
    if requested:
        typer.echo(f"invariant {__version__}")
        raise typer.Exit()


@app.callback()
def _prepare(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_show_version,
            is_eager=True,
            help="Show the version and exit.",
        ),
    ] = False,
) -> None:
    # A character the terminal cannot show must not end the check with a crash.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")


@app.command()
def check(
    config: ConfigOption = DEFAULT_CONFIG_PATH,
    database_url: DatabaseOption = None,
    rule: RuleOption = None,
    output: FormatOption = OutputFormat.TEXT,
    samples: SamplesOption = DEFAULT_SAMPLE_LIMIT,
) -> None:
    """Check every rule once.

    Exits with 0 if all rules hold, 1 if any is violated, and 2 if the check
    could not be completed.
    """
    with _reporting_errors(output):
        url, settings, rules = _load(config, database_url, rule)
        result = run_check(url, settings, rules, samples)
        if output is OutputFormat.JSON:
            typer.echo(to_json(result_as_dict(result)))
        else:
            print_result(Console(), result)
    raise typer.Exit(exit_code(result))


@app.command()
def watch(
    config: ConfigOption = DEFAULT_CONFIG_PATH,
    database_url: DatabaseOption = None,
    rule: RuleOption = None,
    output: FormatOption = OutputFormat.TEXT,
    samples: SamplesOption = DEFAULT_SAMPLE_LIMIT,
    interval: Annotated[
        float,
        typer.Option("--interval", "-i", min=1, help="Seconds between checks."),
    ] = DEFAULT_INTERVAL_SECONDS,
) -> None:
    """Check every rule again and again, and report what changed.

    Keeps going when the database is unreachable. Stop it with Ctrl-C or SIGTERM;
    it then exits with 0.
    """
    with _reporting_errors(output):
        url, settings, rules = _load(config, database_url, rule)
        console = Console()
        if output is OutputFormat.TEXT:
            typer.echo(f"Rules: {len(rules)}. Checking every {interval:g} seconds.")
        try:
            with _sigterm_as_ctrl_c():
                for watch_round in watch_rounds(
                    lambda: run_check(url, settings, rules, samples), interval
                ):
                    if output is OutputFormat.JSON:
                        typer.echo(to_json(round_as_dict(watch_round), indent=None))
                    else:
                        print_round(console, watch_round)
        except KeyboardInterrupt:
            return


@app.command()
def validate(
    config: ConfigOption = DEFAULT_CONFIG_PATH,
    database_url: DatabaseOption = None,
    offline: Annotated[
        bool, typer.Option("--offline", help="Check the file only, without a database.")
    ] = False,
    show_sql: Annotated[
        bool, typer.Option("--show-sql", help="Show the SQL for each rule.")
    ] = False,
) -> None:
    """Check the rules file against the database, without reading any rows.

    Exits with 0 if every rule can be checked, and 2 if not.
    """
    if offline and show_sql:
        raise typer.BadParameter("--show-sql needs a database; remove --offline")
    with _reporting_errors():
        if offline:
            count = len(load_config(config).rules)
            typer.echo(f"{config} is well-formed. Rules: {count}")
            return
        url, settings, rules = _load(config, database_url)
        validations = validate_rules(url, settings, rules)
        print_validation(Console(), validations, show_sql)
    if any(validation.error for validation in validations):
        raise typer.Exit(EXIT_ERROR)


@app.command()
def init(
    path: Annotated[
        Path, typer.Argument(help="Where to write it.")
    ] = DEFAULT_CONFIG_PATH,
) -> None:
    """Create a rules file with examples to start from."""
    with _reporting_errors():
        template = resources.files(__package__).joinpath("template.yaml")
        try:
            with path.open("x", encoding="utf-8") as file:
                file.write(template.read_text(encoding="utf-8"))
        except FileExistsError:
            raise ConfigError(f"{path} already exists; it was not changed") from None
        except OSError as error:
            raise ConfigError(f"cannot write {path}: {error}") from error
        typer.echo(f"Created {path}. Edit the rules, then run: invariant validate")


def _load(
    path: Path, database_url: str | None, rule_names: list[str] | None = None
) -> tuple[str, DatabaseSettings, list[Rule]]:
    config = load_config(path)
    rules = _select_rules(config, rule_names)
    url = resolve_database_url(database_url, config.database, os.environ)
    return url, config.database, rules


def _select_rules(config: Config, names: list[str] | None) -> list[Rule]:
    if not names:
        return list(config.rules)
    known = {rule.name for rule in config.rules}
    unknown = [name for name in names if name not in known]
    if unknown:
        raise ConfigError(f"there is no rule named '{unknown[0]}'")
    return [rule for rule in config.rules if rule.name in names]


@contextmanager
def _sigterm_as_ctrl_c() -> Iterator[None]:
    """Stop cleanly under Docker and systemd, which send SIGTERM."""

    def interrupt(_signal: int, _frame: FrameType | None) -> None:
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, interrupt)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


@contextmanager
def _reporting_errors(output: OutputFormat = OutputFormat.TEXT) -> Iterator[None]:
    try:
        yield
    except InvariantError as error:
        if output is OutputFormat.JSON:
            typer.echo(to_json(error_as_dict(error)))
        typer.echo(f"error: {error}", err=True)
        raise typer.Exit(EXIT_ERROR) from None
    except KeyboardInterrupt:
        raise typer.Exit(EXIT_INTERRUPTED) from None
    except SystemExit:  # how rich reports a closed output
        _discard_output()
        raise typer.Exit(EXIT_ERROR) from None
    except Exception as error:
        if _is_closed_output(error):
            _discard_output()
        else:
            traceback.print_exc()
        raise typer.Exit(EXIT_ERROR) from None


def _is_closed_output(error: Exception) -> bool:
    """Whether the reader stopped early, as in `invariant check | head -1`."""
    if isinstance(error, BrokenPipeError):
        return True
    return (  # Windows also reports it this way
        sys.platform == "win32"
        and isinstance(error, OSError)
        and error.errno == errno.EINVAL
    )


def _discard_output() -> None:
    """Keep Python from failing again when it flushes the output at exit."""
    os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
