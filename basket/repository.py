"""SQLite persistence, transaction boundaries and parameterised SQL reports."""

import json
import sqlite3
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from .date_index import BasketDateIndex
from .domain import ConflictError, ValidationError, integer, iso_date, item_key, member_key


QUERIES = {
    "overview": """
SELECT COUNT(DISTINCT s.transaction_id) AS baskets, COUNT(DISTINCT s.member_number) AS members,
       COUNT(DISTINCT bi.item_id) AS items, COUNT(*) AS basket_lines,
       COALESCE(SUM(bi.source_row_count), 0) AS record_rows,
       MIN(s.day) AS first_date, MAX(s.day) AS last_date
FROM selected s JOIN basket_items bi ON bi.transaction_id = s.transaction_id
""",
    "featured": """
SELECT i.name AS item, COUNT(*) AS baskets, SUM(bi.source_row_count) AS record_rows
FROM selected s JOIN basket_items bi ON bi.transaction_id = s.transaction_id
JOIN items i ON i.item_id = bi.item_id
GROUP BY i.item_id ORDER BY baskets DESC, i.name LIMIT 10
""",
    "least": """
SELECT i.name AS item, COUNT(*) AS baskets, SUM(bi.source_row_count) AS record_rows
FROM selected s JOIN basket_items bi ON bi.transaction_id = s.transaction_id
JOIN items i ON i.item_id = bi.item_id
GROUP BY i.item_id ORDER BY baskets, i.name LIMIT 10
""",
    "members": """
SELECT s.member_number AS member, COUNT(*) AS baskets
FROM selected s GROUP BY s.member_number ORDER BY baskets DESC, member LIMIT 10
""",
    "member_activity": """
SELECT s.member_number AS member, COUNT(DISTINCT s.transaction_id) AS purchase_days,
       SUM(bi.source_row_count) AS record_rows
FROM selected s JOIN basket_items bi ON bi.transaction_id = s.transaction_id
GROUP BY s.member_number ORDER BY purchase_days DESC, member
""",
    "monthly": """
SELECT substr(s.day, 1, 7) AS month, COUNT(*) AS baskets
FROM selected s GROUP BY month ORDER BY month
""",
    "sizes": """
SELECT size, COUNT(*) AS baskets FROM (
    SELECT COUNT(*) AS size FROM selected s
    JOIN basket_items bi ON bi.transaction_id = s.transaction_id GROUP BY s.transaction_id
) GROUP BY size ORDER BY size
""",
    "repeat": """
SELECT s.member_number AS member, i.name AS item, COUNT(*) AS purchase_days
FROM selected s JOIN basket_items bi ON bi.transaction_id = s.transaction_id
JOIN items i ON i.item_id = bi.item_id
GROUP BY s.member_number, i.item_id HAVING COUNT(*) > 1
ORDER BY purchase_days DESC, member, item LIMIT 10
""",
}
ROWS = """
SELECT s.transaction_id, s.member_number, s.day AS date,
       i.name AS item, bi.source_row_count AS record_rows, s.member_number || ':' || s.day AS basket_key
FROM selected s JOIN basket_items bi ON bi.transaction_id = s.transaction_id
JOIN items i ON i.item_id = bi.item_id
ORDER BY s.day, s.member_number, i.name
"""


class BasketRepository:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._daily_snapshot = None
        with self.connect() as conn:
            conn.executescript(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))

    @contextmanager
    def connect(self, write=False):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def state(conn):
        state = dict(conn.execute("SELECT * FROM dataset_state WHERE singleton = 1").fetchone())
        state.pop("singleton")
        state["import_audit"] = json.loads(state["import_audit"]) if state["import_audit"] else None
        return state

    @staticmethod
    def _require_revision(conn, revision):
        current = conn.execute("SELECT revision FROM dataset_state WHERE singleton = 1").fetchone()[0]
        if revision is None or type(revision) is not int or revision != current:
            raise ConflictError("Data changed since this view opened. Reload it before saving.")

    @staticmethod
    def _change(conn, action, detail):
        conn.execute("UPDATE dataset_state SET revision = revision + 1 WHERE singleton = 1")
        conn.execute("INSERT INTO activity(action, detail) VALUES (?, ?)", (action, detail))

    def load(self, batch, name, replace=False, revision=None):
        with self.connect(write=True) as conn:
            previous = self.state(conn)
            if not replace and previous["source_digest"] == batch.digest:
                return {"status": "unchanged", **previous}
            if previous["revision"] > 0 and not replace:
                raise ConflictError("Replacing the working database requires confirmation.")
            if previous["revision"] > 0 or revision is not None:
                self._require_revision(conn, revision)

            conn.execute("DELETE FROM transactions")
            conn.execute("DELETE FROM members")
            conn.execute("DELETE FROM items")
            conn.executemany("INSERT INTO members VALUES (?)", [(m,) for m in sorted({k[0] for k in batch.baskets})])
            products = sorted({item for contents in batch.baskets.values() for item in contents})
            conn.executemany("INSERT INTO items(name) VALUES (?)", [(item,) for item in products])
            conn.executemany(
                "INSERT INTO transactions(member_number, day) VALUES (?, ?)", sorted(batch.baskets)
            )
            items = {row["name"]: row["item_id"] for row in conn.execute("SELECT * FROM items")}
            ids = {
                (row["member_number"], row["day"]): row["transaction_id"]
                for row in conn.execute("SELECT * FROM transactions")
            }
            conn.executemany(
                "INSERT INTO basket_items VALUES (?, ?, ?)",
                ((ids[key], items[item], n) for key, entries in batch.baskets.items() for item, n in entries.items()),
            )
            conn.execute(
                "UPDATE dataset_state SET source_name=?, source_digest=?, import_audit=? WHERE singleton=1",
                (name, batch.digest, json.dumps(batch.audit, ensure_ascii=False)),
            )
            self._change(conn, "Refresh" if previous["revision"] else "Import",
                         f"{name}: {batch.audit['rows']:,} records, {batch.audit['baskets']:,} baskets")
            return {"status": "imported", **self.state(conn)}

    def save_basket(self, payload, basket_id=None):
        member = member_key(payload.get("member"))
        day = iso_date(payload.get("date"))
        entries = payload.get("items")
        if not isinstance(entries, list) or not 1 <= len(entries) <= 5000:
            raise ValidationError("Enter at least one product and at most 5,000.")
        items = {}
        for entry in entries:
            if not isinstance(entry, (tuple, list)) or len(entry) != 2:
                raise ValidationError("Each product needs a name and a row count.")
            item, count = item_key(entry[0]), integer(entry[1], 1, 1000000, "Record rows")
            if item in items:
                raise ValidationError(f"Product listed twice: {item}. Combine its record rows.")
            items[item] = count

        with self.connect(write=True) as conn:
            self._require_revision(conn, payload.get("revision"))
            existing = conn.execute(
                "SELECT transaction_id FROM transactions WHERE member_number=? AND day=?", (member, day)
            ).fetchone()
            if existing and existing[0] != basket_id:
                raise ConflictError("This member already has a basket on that date.")
            conn.execute("INSERT OR IGNORE INTO members VALUES (?)", (member,))
            if basket_id is None:
                action = "Create basket"
                basket_id = conn.execute(
                    "INSERT INTO transactions(member_number, day) VALUES (?,?)", (member, day)
                ).lastrowid
            else:
                action = "Update basket"
                changed = conn.execute(
                    "UPDATE transactions SET member_number=?, day=? WHERE transaction_id=?",
                    (member, day, basket_id),
                ).rowcount
                if not changed:
                    raise ValidationError("Basket no longer exists.")
                conn.execute("DELETE FROM basket_items WHERE transaction_id=?", (basket_id,))
            conn.executemany("INSERT OR IGNORE INTO items(name) VALUES (?)", [(name,) for name in items])
            conn.executemany(
                "INSERT INTO basket_items SELECT ?, item_id, ? FROM items WHERE name=?",
                ((basket_id, count, name) for name, count in items.items()),
            )
            self._change(conn, action, f"Basket #{basket_id}")
            return basket_id

    def delete_basket(self, basket_id, revision):
        with self.connect(write=True) as conn:
            self._require_revision(conn, revision)
            if not conn.execute("DELETE FROM transactions WHERE transaction_id=?", (basket_id,)).rowcount:
                raise ValidationError("Basket no longer exists.")
            self._change(conn, "Delete basket", f"Basket #{basket_id}")

    @staticmethod
    def selection(filters):
        terms, params = [], []
        source = "transactions t"
        for value, clause in [(filters.member, "t.member_number = ?"),
                              (filters.start, "t.day >= ?"), (filters.end, "t.day <= ?")]:
            if value:
                terms.append(clause)
                params.append(value)
        if filters.item:
            # The basket_items primary key guarantees one matching line per selected basket.
            source = ("items wanted JOIN basket_items matched ON matched.item_id = wanted.item_id "
                      "JOIN transactions t ON t.transaction_id = matched.transaction_id")
            terms.append("wanted.name = ?")
            params.append(filters.item)
        if filters.size is not None:
            terms.append("(SELECT COUNT(*) FROM basket_items x WHERE x.transaction_id = t.transaction_id) = ?")
            params.append(filters.size)
        where = " WHERE " + " AND ".join(terms) if terms else ""
        return f"WITH selected AS (SELECT t.* FROM {source}{where})\n", params

    def report_cursor(self, conn, filters, name):
        prefix, params = self.selection(filters)
        sql = prefix + QUERIES[name].strip()
        return sql, params, conn.execute(sql, params)

    def query(self, conn, filters, name):
        sql, params, rows = self.report_cursor(conn, filters, name)
        return {"sql": sql, "parameters": params, "rows": [dict(row) for row in rows]}

    def rows(self, conn, filters):
        prefix, params = self.selection(filters)
        return conn.execute(prefix + ROWS, params)

    def daily_activity(self, conn, filters, revision):
        scope = replace(filters, start="", end="")
        key = revision, scope
        snapshot = self._daily_snapshot
        if snapshot is None or snapshot[0] != key:
            prefix, params = self.selection(scope)
            rows = conn.execute(prefix + "SELECT day, COUNT(*) FROM selected GROUP BY day ORDER BY day", params)
            index = BasketDateIndex(rows)
            # Publish the revision and complete index together. Readers keep their own snapshot.
            self._daily_snapshot = key, index
        else:
            index = snapshot[1]
        return [{"date": day, "baskets": count} for day, count in index.between(filters.start, filters.end)]

    def grouped_items(self, conn, filters):
        prefix, params = self.selection(filters)
        grouped = defaultdict(set)
        for tid, item in conn.execute(prefix + """
            SELECT s.transaction_id, i.name FROM selected s
            JOIN basket_items bi ON bi.transaction_id = s.transaction_id
            JOIN items i ON i.item_id = bi.item_id
        """, params):
            grouped[tid].add(item)
        return grouped.values()

    def page(self, conn, filters, number, size):
        prefix, params = self.selection(filters)
        count = conn.execute(prefix + "SELECT COUNT(*) FROM selected", params).fetchone()[0]
        number = min(number, max(1, (count + size - 1) // size))
        grouped = {}
        for row in conn.execute(prefix + """
            , page AS (SELECT * FROM selected ORDER BY day DESC, member_number LIMIT ? OFFSET ?)
            SELECT p.transaction_id AS id, p.member_number AS member, p.day AS date,
                   i.name AS item, bi.source_row_count AS record_rows
            FROM page p JOIN basket_items bi ON bi.transaction_id = p.transaction_id
            JOIN items i ON i.item_id = bi.item_id
            ORDER BY p.day DESC, p.member_number, i.name
        """, (*params, size, (number - 1) * size)):
            item = grouped.setdefault(row["id"], {
                "id": row["id"], "member": row["member"], "date": row["date"], "items": [],
            })
            item["items"].append([row["item"], row["record_rows"]])
        return {"page": number, "page_size": size, "total": count, "baskets": list(grouped.values())}
