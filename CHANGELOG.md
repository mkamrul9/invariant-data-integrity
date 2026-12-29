# Changelog

## 0.1.0

First release.

* Rules in YAML: a SQL condition per rule, or a query that returns the violating rows.
* Joins worked out from foreign keys.
* `invariant check`, with text and JSON reports and exit codes 0, 1 and 2.
* `invariant validate`, `invariant init` and `invariant watch`.
* Read-only, time-limited checks against one snapshot of a PostgreSQL database.
