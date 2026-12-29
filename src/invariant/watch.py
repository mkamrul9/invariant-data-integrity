"""Repeats a check and works out what changed since the last one."""

import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime

from .engine import CheckResult, RuleResult, Status
from .errors import InvariantError

DEFAULT_INTERVAL_SECONDS = 60.0


@dataclass(frozen=True)
class Round:
    """One check. `result` is None if the check as a whole failed with `error`."""

    started_at: datetime
    result: CheckResult | None
    error: InvariantError | None
    changed: tuple[RuleResult, ...]


def watch(
    check: Callable[[], CheckResult],
    interval: float,
    sleep: Callable[[float], None] = time.sleep,
) -> Iterator[Round]:
    """Check forever, pausing for `interval` seconds after each check.

    The pause starts when a check ends, so a slow check never overlaps the next
    one and the database always gets a rest. A failed check, for example while
    the database restarts, does not end the loop.
    """
    last_seen: dict[str, RuleResult] = {}
    while True:
        started_at = datetime.now(UTC)
        try:
            result = check()
        except InvariantError as error:
            yield Round(started_at, None, error, ())
        else:
            changed = tuple(
                rule_result
                for rule_result in result.rules
                if _has_changed(last_seen.get(rule_result.rule.name), rule_result)
            )
            last_seen = {r.rule.name: r for r in result.rules}
            yield Round(started_at, result, None, changed)
        sleep(interval)


def _has_changed(before: RuleResult | None, now: RuleResult) -> bool:
    if before is None:
        return now.status is not Status.PASSED
    return (before.status, before.violations, before.error) != (
        now.status,
        now.violations,
        now.error,
    )
