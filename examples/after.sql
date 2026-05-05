-- Proposed schema after the next migration.

CREATE TABLE customers (
    id bigint NOT NULL,
    email character varying(255) NOT NULL,
    display_name character varying(120),
    signup_source character varying(40) NOT NULL,
    created_at timestamp with time zone NOT NULL DEFAULT now(),
    PRIMARY KEY (id)
);

CREATE TABLE orders (
    id integer NOT NULL,
    customer_id bigint NOT NULL,
    amount_cents integer NOT NULL,
    status character varying(20) NOT NULL DEFAULT 'pending',
    created_at timestamp with time zone NOT NULL DEFAULT now(),
    PRIMARY KEY (id),
    FOREIGN KEY (customer_id) REFERENCES customers (id)
);

CREATE TABLE order_events (
    id bigint NOT NULL,
    order_id bigint NOT NULL,
    event_type character varying(40) NOT NULL,
    payload jsonb,
    created_at timestamp with time zone NOT NULL DEFAULT now(),
    PRIMARY KEY (id),
    FOREIGN KEY (order_id) REFERENCES orders (id)
);

CREATE INDEX idx_customers_email ON customers (email);
CREATE INDEX idx_orders_status_created_at ON orders (status, created_at);
CREATE INDEX idx_order_events_order_id ON order_events (order_id);
