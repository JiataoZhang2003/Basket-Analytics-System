"""Compare the indexed product selection with its former correlated query."""

import json
import platform
import shutil
import sqlite3
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from basket.domain import BasketFilter
from basket.repository import BasketRepository, QUERIES, ROWS


def previous_selection(filters):
    """Reproduce the pre-optimisation query for an independent baseline."""
    predicates, parameters = [], []
    for value, predicate in (
        (filters.member, "t.member_number = ?"),
        (filters.start, "t.day >= ?"),
        (filters.end, "t.day <= ?"),
    ):
        if value:
            predicates.append(predicate)
            parameters.append(value)
    if filters.item:
        predicates.append("""
            EXISTS (SELECT 1 FROM basket_items x JOIN items i ON i.item_id = x.item_id
                    WHERE x.transaction_id = t.transaction_id AND i.name = ?)
        """.strip())
        parameters.append(filters.item)
    if filters.size is not None:
        predicates.append("(SELECT COUNT(*) FROM basket_items x WHERE x.transaction_id = t.transaction_id) = ?")
        parameters.append(filters.size)
    where = " WHERE " + " AND ".join(predicates) if predicates else ""
    return f"WITH selected AS (SELECT t.* FROM transactions t{where})\n", parameters


def verify_catalogue(conn):
    """Check the exact basket IDs for each supplied product."""
    items = [row[0] for row in conn.execute("SELECT name FROM items ORDER BY name")]
    for item in items:
        scope = BasketFilter(item=item)
        keys = "SELECT transaction_id FROM selected ORDER BY transaction_id"
        before, after = (list(conn.execute(prefix + keys, bindings))
                         for prefix, bindings in (previous_selection(scope), BasketRepository.selection(scope)))
        if before != after:
            raise AssertionError(f"Basket IDs differ for {item!r}")
    return len(items)


def compare(conn, filters):
    before, before_args = previous_selection(filters)
    after, after_args = BasketRepository.selection(filters)
    before_sql, after_sql = (prefix + QUERIES["overview"].strip() for prefix in (before, after))
    queries = {"previous": (before_sql, before_args), "indexed": (after_sql, after_args)}

    old_summary = dict(conn.execute(*queries["previous"]).fetchone())
    new_summary = dict(conn.execute(*queries["indexed"]).fetchone())
    old_detail = list(conn.execute(before + ROWS, before_args))
    new_detail = list(conn.execute(after + ROWS, after_args))
    if old_summary != new_summary or old_detail != new_detail:
        raise AssertionError(f"Summary or full basket detail differs for {filters}")

    samples = {name: [] for name in queries}
    for statement in queries.values():
        conn.execute(*statement).fetchall()
    for repeat in range(9):
        order = tuple(queries) if repeat % 2 == 0 else tuple(reversed(queries))
        for name in order:
            started = perf_counter_ns()
            for _ in range(10):
                conn.execute(*queries[name]).fetchall()
            samples[name].append((perf_counter_ns() - started) / 10_000_000)
    return {
        "filters": {key: value for key, value in vars(filters).items() if value is not None and value != ""},
        "matching_output": {"baskets": new_summary["baskets"], "basket_lines": len(new_detail)},
        "query_plan": {name: [row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + sql, args)]
                       for name, (sql, args) in queries.items()},
        "median_ms": {name: round(median(values), 4) for name, values in samples.items()},
    }


def main():
    root = Path(__file__).resolve().parent
    specs = {
        "common_product": BasketFilter(item="whole milk"),
        "rare_product": BasketFilter(item="preservation products"),
        "combined_filter": BasketFilter(item="whole milk", start="2015-12-01", end="2015-12-30", size=2),
    }
    with TemporaryDirectory() as scratch:
        database = Path(scratch) / "baskets.sqlite3"
        shutil.copyfile(root / "data/baskets.sqlite3", database)
        repo = BasketRepository(database)
        with repo.connect() as conn:
            catalogue_size = verify_catalogue(conn)
            cases = {name: compare(conn, filters) for name, filters in specs.items()}
            combined = cases["combined_filter"]["matching_output"]
            if combined != {"baskets": 46, "basket_lines": 92}:
                raise AssertionError(f"Unexpected combined-filter baseline: {combined}")
    print(json.dumps({
        "environment": {"python": platform.python_version(), "sqlite": sqlite3.sqlite_version},
        "method": "One local connection, both statements warmed, nine alternating batches of ten executions "
                  "with results fetched. Median time per execution in milliseconds.",
        "products_with_matching_basket_ids": catalogue_size,
        "summaries_and_full_detail_match": True,
        "cases": cases,
    }, indent=2))


if __name__ == "__main__":
    main()
