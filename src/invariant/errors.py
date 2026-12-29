"""Errors that Invariant reports to the user without a traceback.

All of them mean "the check could not be completed", so they lead to exit
code 2. A rule that finds bad data is a result, not an error.
"""


class InvariantError(Exception):
    """Base class for every expected failure."""

    kind = "error"


class ConfigError(InvariantError):
    """The rules file is missing, malformed or contradictory."""

    kind = "config"


class RuleError(InvariantError):
    """A single rule cannot be turned into a query for this database."""

    kind = "rule"


class DatabaseError(InvariantError):
    """The database cannot be reached, or the connection was lost."""

    kind = "database"
