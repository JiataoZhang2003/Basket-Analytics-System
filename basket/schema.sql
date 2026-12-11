CREATE TABLE IF NOT EXISTS members (
    member_number TEXT PRIMARY KEY NOT NULL CHECK(length(member_number) BETWEEN 1 AND 24)
);
CREATE TABLE IF NOT EXISTS items (
    item_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE CHECK(length(name) BETWEEN 1 AND 120)
);
CREATE TABLE IF NOT EXISTS transactions (
    transaction_id INTEGER PRIMARY KEY AUTOINCREMENT,
    member_number TEXT NOT NULL REFERENCES members(member_number),
    day TEXT NOT NULL CHECK(day GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    UNIQUE(member_number, day)
);
CREATE TABLE IF NOT EXISTS basket_items (
    transaction_id INTEGER NOT NULL REFERENCES transactions(transaction_id) ON DELETE CASCADE,
    item_id INTEGER NOT NULL REFERENCES items(item_id),
    source_row_count INTEGER NOT NULL CHECK(typeof(source_row_count) = 'integer' AND source_row_count > 0),
    PRIMARY KEY(transaction_id, item_id)
);
CREATE INDEX IF NOT EXISTS transactions_day ON transactions(day);
CREATE INDEX IF NOT EXISTS basket_items_item ON basket_items(item_id, transaction_id);
CREATE TABLE IF NOT EXISTS dataset_state (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    revision INTEGER NOT NULL CHECK(revision >= 0),
    source_name TEXT,
    source_digest TEXT,
    import_audit TEXT
);
INSERT OR IGNORE INTO dataset_state(singleton, revision) VALUES (1, 0);
CREATE TABLE IF NOT EXISTS activity (
    event_id INTEGER PRIMARY KEY,
    timestamp_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    action TEXT NOT NULL,
    detail TEXT NOT NULL
);
