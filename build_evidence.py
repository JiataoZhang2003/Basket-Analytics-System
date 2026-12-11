"""Regenerate data exports, executed SQL and offline algorithm evaluation."""

import csv
import io
import json
import platform
import random
import sqlite3
import statistics
import tempfile
import time
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

from basket.domain import BasketFilter, CsvLoader, ItemGraph
from basket.repository import BasketRepository, QUERIES
from basket.web import export_rows

PAIR_SQL = """
SELECT x.name AS first, y.name AS second, COUNT(*) AS shared_baskets
FROM basket_items a
JOIN basket_items b ON b.transaction_id = a.transaction_id
JOIN items x ON x.item_id = a.item_id
JOIN items y ON y.item_id = b.item_id
WHERE x.name < y.name
GROUP BY x.name, y.name
ORDER BY shared_baskets DESC, first, second
""".strip()
PLAN_SQL = "SELECT COUNT(*) FROM transactions WHERE day BETWEEN ? AND ?"


def check_reconciliation(source, stored):
    expected = Counter()
    with source.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            day, month, year = row["Date"].strip().split("-")
            key = (row["Member_number"].strip(), f"{year}-{month}-{day}",
                   " ".join(row["itemDescription"].split()).casefold())
            expected[key] += 1
    observed = {(row["member_number"], row["date"], row["item"]): row["record_rows"] for row in stored}
    if len(observed) != len(stored) or expected != observed:
        raise ValueError("Database basket-product rows do not reconcile to the source CSV.")
    for row in stored:
        if row["basket_key"] != f"{row['member_number']}:{row['date']}":
            raise ValueError("A stored basket was exported with an incorrect business key.")
    return {"unique_basket_product_keys": len(observed), "source_rows": sum(expected.values()),
            "all_multiplicities_and_keys_match": True}


def verify_combined_selection(repo, conn, batch):
    filters = BasketFilter(item="whole milk", start="2015-12-01", end="2015-12-30", size=2)
    expected = {
        (member, day, product): count
        for (member, day), products in batch.baskets.items()
        if filters.start <= day <= filters.end and filters.item in products and len(products) == filters.size
        for product, count in products.items()
    }
    rows = list(repo.rows(conn, filters))
    export = export_rows(rows)
    observed = {
        (row["member_number"], row["date"], row["item"]): int(row["record_rows"])
        for row in csv.DictReader(io.StringIO(export.decode("utf-8-sig"), newline=""))
    }
    report = repo.query(conn, filters, "overview")
    summary = report["rows"][0]
    if observed != expected or len(rows) != len(expected) or summary["basket_lines"] != len(expected):
        raise ValueError("Filtered export and SQL do not match the independently selected source rows.")
    if summary["baskets"] != len({(member, day) for member, day, _ in expected}):
        raise ValueError("Filtered SQL basket count does not match the source.")
    return report, export


class TracedRepository(BasketRepository):
    """Capture statements executed against a temporary database with synthetic data."""

    @contextmanager
    def connect(self, write=False):
        with super().connect(write=write) as conn:
            if hasattr(self, "statements"):
                conn.set_trace_callback(self.statements.append)
            yield conn


def demonstrate_crud():
    with tempfile.TemporaryDirectory() as directory:
        repo = TracedRepository(Path(directory) / "demo.sqlite3")
        repo.statements = []
        member = BasketFilter(member="0001")
        payload = {"member": "0001", "date": "2015-04-15", "items": [["tea", 1]], "revision": 0}
        basket_id = repo.save_basket(payload)
        with repo.connect() as conn:
            created = [dict(row) for row in repo.rows(conn, member)]
        repo.save_basket({**payload, "items": [["tea", 2]], "revision": 1}, basket_id)
        with repo.connect() as conn:
            updated = [dict(row) for row in repo.rows(conn, member)]
        repo.delete_basket(basket_id, 2)
        with repo.connect() as conn:
            removed = [dict(row) for row in repo.rows(conn, member)]
        if len(created) != 1 or len(updated) != 1 or removed:
            raise ValueError("Unexpected result in the CRUD demonstration.")
        if (created[0]["record_rows"], updated[0]["record_rows"]) != (1, 2):
            raise ValueError("Unexpected row multiplicity in the CRUD demonstration.")
        statements = [sql.strip() for sql in repo.statements if "activity" not in sql and sql != "COMMIT"]
        return {"insert_result": created, "update_result": updated, "delete_result": removed,
                "executed_sql": statements}


def evaluate(batch, cutoff):
    """Test whether one product suggests a different product from the same future basket."""
    train = [contents for (_, day), contents in batch.baskets.items() if day < cutoff]
    future = [sorted(contents) for (_, day), contents in sorted(batch.baskets.items())
              if day >= cutoff and len(contents) >= 2]
    graph = ItemGraph(train)
    popularity = sorted(graph.frequency, key=lambda item: (-graph.frequency[item], item))
    outcomes = {name: {"hits": 0, "lists": 0} for name in ("popularity", "count", "lift")}
    rng = random.Random(42)
    unknown_anchors = 0
    for basket in future:
        anchor, hidden = rng.sample(basket, 2)
        unknown_anchors += anchor not in graph.frequency
        rankings = {
            "popularity": [item for item in popularity if item != anchor][:5],
            **{name: [row["item"] for row in graph.recommend(anchor, 10, 5, name)]
               for name in ("count", "lift")},
        }
        for name, predicted in rankings.items():
            outcomes[name]["hits"] += hidden in predicted
            outcomes[name]["lists"] += bool(predicted)
    for stats in outcomes.values():
        stats["hit_at_5"] = stats["hits"] / len(future)
        stats["coverage"] = stats["lists"] / len(future)
    return {"cutoff": cutoff, "training_baskets": len(train), "test_baskets": len(future),
            "unknown_anchors": unknown_anchors, "seed": 42, "minimum_shared_baskets": 10,
            "rankings": outcomes}


def elapsed(operation):
    operation()
    samples = []
    for _ in range(9):
        start = time.perf_counter()
        operation()
        samples.append((time.perf_counter() - start) * 1000)
    return round(statistics.median(samples), 3)


def main():
    root = Path(__file__).resolve().parent
    output = root / "evidence"
    output.mkdir(exist_ok=True)
    source = root / "data/Supermarket_dataset_PAI.csv"
    batch = CsvLoader().read(source.read_bytes())
    repo = BasketRepository(root / "data/baskets.sqlite3")
    dates = ("2015-10-01", "2015-10-31")
    with repo.connect() as conn:
        state = repo.state(conn)
        if state["source_digest"] != batch.digest or state["revision"] != 1:
            raise SystemExit("Evidence expects the bundled database at its original import revision.")
        stored = list(repo.rows(conn, BasketFilter()))
        reconciliation = check_reconciliation(source, stored)
        (output / "cleaned_basket_records.csv").write_bytes(export_rows(stored))
        reports = {name: repo.query(conn, BasketFilter(), name) for name in QUERIES}
        (output / "member_activity.csv").write_bytes(
            export_rows(reports["member_activity"]["rows"], ("member", "purchase_days", "record_rows"), ()))
        reports["milk_october"] = repo.query(
            conn, BasketFilter(item="whole milk", start=dates[0], end=dates[1]), "featured")
        reports["milk_december_size_two"], selection_csv = verify_combined_selection(repo, conn, batch)
        (output / "filtered_milk_december_size_two.csv").write_bytes(selection_csv)
        reports["member_1000_activity"] = repo.query(conn, BasketFilter(member="1000"), "member_activity")
        groups = list(repo.grouped_items(conn, BasketFilter()))
        graph = ItemGraph(groups)
        sql_edges = [tuple(row) for row in conn.execute(PAIR_SQL)]
        assert sql_edges == graph.pairs(len(sql_edges) + 1), "Graph and SQL edges differ."
        plan = [row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + PLAN_SQL, dates)]
        product_search = repo.query(conn, BasketFilter(item="whole milk"), "overview")
        filter_plans = {}
        for label, report in (("member", reports["member_1000_activity"]), ("product", product_search)):
            plan_rows = conn.execute("EXPLAIN QUERY PLAN " + report["sql"], report["parameters"])
            filter_plans[label] = {"sql": report["sql"], "parameters": report["parameters"],
                                   "plan": [row[3] for row in plan_rows]}
        graph_evidence = {
            "vertices": len(graph.frequency), "edges": len(sql_edges), "all_edges_match_sql": True,
            "top_pairs": sql_edges[:15], "whole_milk_baskets": graph.frequency["whole milk"],
            "count_ranked_neighbors": graph.recommend("whole milk", 10, 10, "count"),
            "lift_ranked_neighbors": graph.recommend("whole milk", 10, 10, "lift"),
            "bfs_depth_2_min_10": graph.bfs("whole milk", 2, 10),
            "build_graph_median_ms": elapsed(lambda: ItemGraph(groups)),
            "pair_sql_median_ms": elapsed(lambda: conn.execute(PAIR_SQL).fetchall()),
            "benchmark": "Nine repeats after warm-up. Graph timing excludes reading and sorting. SQL timing includes fetch and result ordering.",
        }
        crud = demonstrate_crud()
        result = {
            "environment": {"python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
                            "platform": platform.platform()},
            "dataset": state, "sql_reports": reports, "pair_sql": PAIR_SQL, "date_index_query": PLAN_SQL,
            "date_index_bindings": dates, "date_index_plan": plan,
            "database_integrity": conn.execute("PRAGMA integrity_check").fetchone()[0],
            "foreign_key_violations": len(conn.execute("PRAGMA foreign_key_check").fetchall()),
            "reconciliation": reconciliation, "crud_demo": crud,
            "filter_query_plans": filter_plans,
            "graph": graph_evidence, "recommendation_evaluation": evaluate(batch, "2015-10-01"),
            "recommendation_earlier_cutoff": evaluate(batch, "2015-07-01"),
        }
    (output / "results.json").write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    sections = ["EXECUTED SQLITE QUERIES AND RESULTS", "Full results and algorithm evidence are in results.json."]
    for name, report in reports.items():
        sections.append(f"{name.upper()}\n\n{report['sql']}\n\nBindings: {report['parameters']}\n\n"
                        + json.dumps(report["rows"][:10], ensure_ascii=False, indent=2))
    sections += [f"GRAPH CROSS-CHECK\n\n{PAIR_SQL}\n\nAll {len(sql_edges)} SQL edges matched Python.",
                 f"QUERY PLAN\n\nEXPLAIN QUERY PLAN {PLAN_SQL}\nBindings: {dates}\n" + "\n".join(plan),
                 *[f"{label.upper()} FILTER PLAN\n\nEXPLAIN QUERY PLAN {result['sql']}\n"
                   f"Bindings: {result['parameters']}\n" + "\n".join(result["plan"])
                   for label, result in filter_plans.items()],
                 "CRUD TRACE ON A TEMPORARY DATABASE\n\n"
                 "SQLite trace output shows bound values expanded. The application uses placeholders.\n\n"
                 + "\n\n".join(crud["executed_sql"]) + "\n\nREAD BACK\n"
                 + json.dumps({key: value for key, value in crud.items() if key != "executed_sql"}, indent=2)]
    (output / "sql_examples.txt").write_text("\n\n".join(sections) + "\n", encoding="utf-8")
    print(json.dumps({key: result[key] for key in ("environment", "date_index_plan", "recommendation_evaluation",
                                                  "recommendation_earlier_cutoff")},
                     indent=2))
    print(json.dumps({key: graph_evidence[key] for key in ("build_graph_median_ms", "pair_sql_median_ms")}))


if __name__ == "__main__":
    main()
