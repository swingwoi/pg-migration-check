# pg-migration-check

Diff two Postgres schema dumps and flag the changes that commonly break
production migrations: dropped columns, `NOT NULL` added without `DEFAULT`,
type narrowing, dropped indexes, foreign keys without a supporting index.

Designed as a **last-look tripwire** in CI, not a planner. It cannot
verify that your data is compatible with a proposed change. It can tell
you when the *shape* of the change is risky.

## Install

No external dependencies. Python 3.9+.

```bash
git clone https://github.com/swingwoi/pg-migration-check.git
cd pg-migration-check
python pg_migration_check.py examples/before.sql examples/after.sql
```

## Usage

```bash
# Compare two pg_dump --schema-only outputs
pg_dump --schema-only -d mydb_prod > before.sql
pg_dump --schema-only -d mydb_staging > after.sql
python pg_migration_check.py before.sql after.sql

# Markdown report for PR description
python pg_migration_check.py before.sql after.sql --format markdown > migration-report.md

# Fail CI on any error-severity finding
python pg_migration_check.py before.sql after.sql --fail-on error
```

## What it catches

| Code | Severity | What it means |
|---|---|---|
| `table-dropped` | error | A table that existed in `before` no longer exists in `after`. Application reads/writes may still reference it. |
| `column-dropped` | error | A column that existed is gone. Any code path selecting it will error. |
| `not-null-without-default` | error | A nullable column became `NOT NULL` with no `DEFAULT`. Existing NULL rows will fail the migration. |
| `column-type-family-change` | warning | Type moved between families (e.g. `text` → `integer`). Cast path must be explicit. |
| `int-narrowing` | warning | Integer type narrowed (e.g. `bigint` → `integer`). Out-of-range values fail. |
| `varchar-shrink` | warning | `varchar(N)` shortened. Existing longer values will be rejected. |
| `index-dropped` | warning | Named index dropped. Query plans relying on it may regress. |
| `fk-without-index` | info | A foreign key column in `after` has no covering index. Joins and cascading deletes will sequential-scan. |
| `table-added` | info | New table. Informational only. |

## Example

```text
$ python pg_migration_check.py examples/before.sql examples/after.sql

pg-migration-check — 6 finding(s):

  [ERROR  ] not-null-without-default       customers.signup_source
            Column 'customers.signup_source' is now NOT NULL with no DEFAULT. Existing NULL rows will block the migration.
  [ERROR  ] column-dropped                 orders.legacy_ref
            Column 'orders.legacy_ref' dropped. Reads referencing it will error.
  [WARNING] int-narrowing                  orders.id
            Integer type narrowed from bigint to integer. Out-of-range values will fail.
  [WARNING] index-dropped                  orders.idx_orders_customer_id
            Index 'idx_orders_customer_id' on 'orders' dropped. Check query plans that may have relied on it.
  [INFO   ] table-added                    order_events
            New table 'order_events' added.
  [INFO   ] fk-without-index               orders.customer_id
            FK column 'orders.customer_id' has no supporting index. Joins and cascading deletes may scan.
```

## Limitations

- Regex-based parsing of `CREATE TABLE`, `CREATE INDEX`, and inline / table-level
  constraints. Comments, `ALTER TABLE` statements after the initial create, and
  custom domain types are not parsed.
- Best results when the inputs are produced from `pg_dump --schema-only`
  (consistent formatting). Hand-written DDL works too if it's reasonably
  conventional.
- Renames cannot be reliably detected from DDL alone. A renamed column appears
  as a drop plus an add, with two findings.
- The tool inspects schema, not data. A type widening is reported as
  family-change because it is rarely safe without an explicit cast path —
  this is intentional conservatism.

## License

MIT. See [`LICENSE`](LICENSE).
