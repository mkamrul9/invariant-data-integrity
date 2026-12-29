"""Formats results for people (text) and for programs (JSON)."""

import json
from typing import Any

from rich.console import Console
from rich.text import Text

from . import __version__
from .engine import CheckResult, RuleResult, RuleValidation, Sample, Status
from .errors import InvariantError
from .watch import Round

EXIT_OK = 0
EXIT_VIOLATIONS = 1
EXIT_ERROR = 2

_EXIT_CODES = {
    Status.PASSED: EXIT_OK,
    Status.VIOLATED: EXIT_VIOLATIONS,
    Status.ERROR: EXIT_ERROR,
}
_MARKS = {
    Status.PASSED: ("✓", "ok", "green"),
    Status.VIOLATED: ("✗", "FAIL", "red"),
    Status.ERROR: ("!", "ERROR", "yellow"),
}
_MAX_VALUE_LENGTH = 80


def exit_code(result: CheckResult) -> int:
    return _EXIT_CODES[result.status]


def result_as_dict(result: CheckResult) -> dict[str, Any]:
    return {
        "invariant_version": __version__,
        "status": result.status.value,
        "exit_code": exit_code(result),
        "started_at": result.started_at.isoformat(timespec="milliseconds"),
        "duration_seconds": round(result.duration, 3),
        "database": {
            "server_version": result.database.server_version,
            "host": result.database.host,
            "port": result.database.port,
            "name": result.database.name,
        },
        "summary": {
            "rules": len(result.rules),
            "passed": result.count(Status.PASSED),
            "violated": result.count(Status.VIOLATED),
            "errors": result.count(Status.ERROR),
            "rows_checked": result.rows_checked,
            "violations": result.violations,
        },
        "rules": [_rule_as_dict(rule_result) for rule_result in result.rules],
    }


def _rule_as_dict(result: RuleResult) -> dict[str, Any]:
    return {
        "name": result.rule.name,
        "description": result.rule.description,
        "status": result.status.value,
        "rows_checked": result.rows_checked,
        "violations": result.violations,
        "undecided": result.undecided,
        "samples": list(result.samples),
        "error": result.error,
        "duration_seconds": round(result.duration, 3),
    }


def error_as_dict(error: InvariantError) -> dict[str, Any]:
    return {
        "invariant_version": __version__,
        "status": Status.ERROR.value,
        "exit_code": EXIT_ERROR,
        "error": {"kind": error.kind, "message": str(error)},
    }


def round_as_dict(watch_round: Round) -> dict[str, Any]:
    if watch_round.result is not None:
        document = result_as_dict(watch_round.result)
    else:
        assert watch_round.error is not None
        document = error_as_dict(watch_round.error)
        document["started_at"] = watch_round.started_at.isoformat(
            timespec="milliseconds"
        )
    document["changed"] = [changed.rule.name for changed in watch_round.changed]
    return document


def to_json(document: dict[str, Any], indent: int | None = 2) -> str:
    return json.dumps(document, indent=indent)


def print_result(console: Console, result: CheckResult) -> None:
    database = result.database
    where = f" on {database.host}:{database.port}" if database.host else ""
    _print(console, f"Invariant v{__version__}\n", "bold")
    _print(
        console,
        f"Database: PostgreSQL {database.server_version}, {database.name}{where}",
    )
    _print(console, f"Rules: {len(result.rules)}")
    _print(console, f"Records checked: {result.rows_checked:,}\n")

    for rule_result in result.rules:
        print_rule_result(console, rule_result)

    _print(console, f"\n{_summary(result)}", _MARKS[result.status][2])
    _print(console, f"Exit code: {exit_code(result)}")


def print_rule_result(console: Console, result: RuleResult) -> None:
    rows = _count(result.rows_checked, "row")
    if result.status is Status.PASSED:
        detail = f" ({rows})" if rows else ""
    elif result.status is Status.VIOLATED:
        detail = f": {_count(result.violations, 'violation')}"
        detail += f" in {rows}" if rows else ""
    else:
        detail = ": could not be checked"
    _print_marked(console, result.status, result.rule.name, detail)

    if result.error:
        _print_detail(console, result.error)
    if result.status is Status.VIOLATED:
        if result.rule.description:
            _print_detail(console, result.rule.description)
        if result.rule.check:
            _print_detail(console, f"check: {_one_line(result.rule.check.text)}")
        if result.rule.when:
            _print_detail(console, f"when: {_one_line(result.rule.when.text)}")
        for sample in result.samples:
            _print_detail(console, f"- {_format_sample(sample)}")
        hidden = result.violations - len(result.samples)
        if result.samples and hidden:
            _print_detail(console, f"- and {hidden:,} more")
    if result.undecided:
        _print_detail(
            console,
            f"note: {_count(result.undecided, 'row')} could not be decided, "
            "because a value was NULL",
        )


def print_round(console: Console, watch_round: Round) -> None:
    """Print one line per check, so silence always means the watcher has stopped."""
    time = watch_round.started_at.strftime("%Y-%m-%d %H:%M:%SZ")
    if watch_round.result is None:
        color = _MARKS[Status.ERROR][2]
        _print(console, f"{time}  check failed: {watch_round.error}", color)
        return
    result = watch_round.result
    _print(console, f"{time}  {_summary(result)}", _MARKS[result.status][2])
    for changed in watch_round.changed:
        print_rule_result(console, changed)


def print_validation(
    console: Console, validations: list[RuleValidation], show_sql: bool
) -> None:
    for validation in validations:
        status = Status.ERROR if validation.error else Status.PASSED
        _print_marked(console, status, validation.rule.name)
        if validation.error:
            _print_detail(console, validation.error)
        if show_sql and validation.compiled:
            for query in (
                validation.compiled.count_sql,
                validation.compiled.sample_sql,
            ):
                _print_detail(console, f"{query};\n")
    broken = sum(validation.error is not None for validation in validations)
    total = _count(len(validations), "rule")
    if broken:
        _print(console, f"\n{broken} of {total} cannot be checked.", "yellow")
    else:
        _print(console, f"\n{total} can be checked against this database.", "green")


def _summary(result: CheckResult) -> str:
    parts = []
    if result.violations:
        rules = _count(result.count(Status.VIOLATED), "rule")
        parts.append(f"{_count(result.violations, 'violation')} found in {rules}.")
    if errors := result.count(Status.ERROR):
        parts.append(f"{_count(errors, 'rule')} could not be checked.")
    return " ".join(parts) or "No violations found."


def _print_marked(
    console: Console, status: Status, name: str, detail: str = ""
) -> None:
    symbol, word, color = _MARKS[status]
    mark = symbol if _can_show_symbols(console) else word
    line = Text.assemble((f"{mark} {name}", color), detail)
    console.print(line, soft_wrap=True, highlight=False)


def _can_show_symbols(console: Console) -> bool:
    try:
        "".join(symbol for symbol, _, _ in _MARKS.values()).encode(console.encoding)
    except (UnicodeEncodeError, LookupError):
        return False
    return True


def _print(console: Console, text: str, style: str = "") -> None:
    # Text objects are never read as rich markup, so '[red]' in data stays as is.
    console.print(Text(text, style=style), soft_wrap=True, highlight=False)


def _print_detail(console: Console, text: str) -> None:
    for line in text.split("\n"):
        _print(console, f"    {line}" if line else "")


def _format_sample(sample: Sample) -> str:
    return ", ".join(f"{name}={_format_value(v)}" for name, v in sample.items())


def _format_value(value: str | None) -> str:
    if value is None:
        return "NULL"
    if len(value) > _MAX_VALUE_LENGTH:
        value = value[:_MAX_VALUE_LENGTH] + "..."
    # Data must not be able to move the cursor or recolor the terminal.
    return "".join(
        c if c.isprintable() else c.encode("unicode_escape").decode() for c in value
    )


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _count(number: int | None, noun: str) -> str:
    if number is None:
        return ""
    return f"{number:,} {noun}" + ("" if number == 1 else "s")
