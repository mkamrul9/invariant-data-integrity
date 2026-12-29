"""The command line interface.

Exit codes are a promise to scripts and CI pipelines:

    0    every rule holds
    1    at least one rule is violated
    2    the check could not be completed
    130  interrupted with Ctrl-C

Python and Typer both exit with 1 on a crash or on Ctrl-C, which would read as
"your data is wrong". `_reporting_errors` makes sure that never happens.
"""

import os
import sys
import traceback
from collections.abc import Iterator
from contextlib import contextmanager
from enum import StrEnum
from importlib import resources
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console

from . import __version__
from .config import (
    DEFAULT_CONFIG_PATH,
    Config,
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
    print_validation,
    result_as_dict,
    to_json,
)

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
        loaded = load_config(config)
        rules = _select_rules(loaded, rule)
        url = resolve_database_url(database_url, loaded.database, os.environ)
        result = run_check(url, loaded.database, rules, samples)
        if output is OutputFormat.JSON:
            typer.echo(to_json(result_as_dict(result)))
        else:
            print_result(Console(), result)
    raise typer.Exit(exit_code(result))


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
        loaded = load_config(config)
        if offline:
            typer.echo(f"{config} is well-formed. Rules: {len(loaded.rules)}")
            return
        url = resolve_database_url(database_url, loaded.database, os.environ)
        validations = validate_rules(url, loaded.database, loaded.rules)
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


def _select_rules(config: Config, names: list[str] | None) -> list[Rule]:
    if not names:
        return list(config.rules)
    known = {rule.name for rule in config.rules}
    unknown = [name for name in names if name not in known]
    if unknown:
        raise ConfigError(f"there is no rule named '{unknown[0]}'")
    return [rule for rule in config.rules if rule.name in names]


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
    except Exception:
        traceback.print_exc()
        raise typer.Exit(EXIT_ERROR) from None
