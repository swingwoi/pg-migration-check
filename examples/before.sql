-- Snapshot of production schema, schema-only dump.

CREATE TABLE customers (
    id bigint NOT NULL,
    email character varying(255) NOT NULL,
    display_name character varying(120),
    signup_source character varying(40),
    created_at timestamp with time zone NOT NULL DEFAULT now(),
    PRIMARY KEY (id)
);

CREATE TABLE orders (
    id bigint NOT NULL,
    customer_id bigint NOT NULL,
    legacy_ref character varying(40),
    amount_cents integer NOT NULL,
    status character varying(20) NOT NULL DEFAULT 'pending',
    created_at timestamp with time zone NOT NULL DEFAULT now(),
    PRIMARY KEY (id),
    FOREIGN KEY (customer_id) REFERENCES customers (id)
);

CREATE INDEX idx_customers_email ON customers (email);
CREATE INDEX idx_orders_customer_id ON orders (customer_id);
CREATE INDEX idx_orders_status_created_at ON orders (status, created_at);
