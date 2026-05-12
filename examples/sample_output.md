# pg-migration-check report

Total findings: **6**

## ERROR (2)

- **not-null-without-default** — `customers.signup_source`
  - Column 'customers.signup_source' is now NOT NULL with no DEFAULT. Existing NULL rows will block the migration.
- **column-dropped** — `orders.legacy_ref`
  - Column 'orders.legacy_ref' dropped. Reads referencing it will error.

## WARNING (2)

- **int-narrowing** — `orders.id`
  - Integer type narrowed from bigint to integer. Out-of-range values will fail.
- **index-dropped** — `orders.idx_orders_customer_id`
  - Index 'idx_orders_customer_id' on 'orders' dropped. Check query plans that may have relied on it.

## INFO (2)

- **table-added** — `order_events`
  - New table 'order_events' added.
- **fk-without-index** — `orders.customer_id`
  - FK column 'orders.customer_id' has no supporting index. Joins and cascading deletes may scan.

