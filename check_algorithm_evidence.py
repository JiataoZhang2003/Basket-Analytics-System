"""Compare the dashboard algorithms with full-sort and SQLite baselines."""

import json
import shutil
import tempfile
from pathlib import Path

from basket.domain import BasketFilter, ItemGraph
from basket.repository import BasketRepository
from basket.web import Dashboard
from build_evidence import PAIR_SQL


def verify_graph_and_heap(repo, conn):
    graph = ItemGraph(repo.grouped_items(conn, BasketFilter()))
    expected_pairs = [tuple(row) for row in conn.execute(PAIR_SQL)]
    ranks = ("count", "confidence", "lift")
    limits = (1, 5, 10, 100)
    thresholds = (1, 10)
    comparisons = 0
    for anchor in sorted(graph.frequency):
        for minimum in thresholds:
            scores = list(graph._scores(anchor, minimum))
            for rank in ranks:
                ordered = sorted(scores, key=lambda row: (-row[rank], -row["count"], row["item"]))
                for limit in limits:
                    if graph.recommend(anchor, minimum, limit, rank) != ordered[:limit]:
                        raise ValueError(f"Heap and sort disagree for {anchor}, {rank}, {minimum}, {limit}.")
                    comparisons += 1
    for limit in (*limits, len(expected_pairs)):
        if graph.pairs(limit) != expected_pairs[:limit]:
            raise ValueError(f"Graph pair results disagree with SQL for {limit} pairs.")
    return {
        "graph": {"products": len(graph.frequency), "edges_verified_against_sql": len(expected_pairs)},
        "heap": {"matched_full_sort": comparisons, "ranks": ranks, "minimum_shared_baskets": thresholds,
                 "limits": limits, "count_top_five_for_whole_milk": [
                     row["item"] for row in graph.recommend("whole milk", 10, 5, "count")
                 ]},
    }


def verify_date_ranges(app, conn):
    scopes = (
        {},
        {"start": "2015-12-01"},
        {"end": "2014-01-01"},
        {"start": "2015-12-01", "end": "2015-12-30", "item": "whole milk", "size": "2"},
        {"start": "2015-12-01", "end": "2015-12-01", "item": "whole milk", "size": "2"},
        {"start": "2020-01-01", "end": "2020-12-31"},
        {"start": "2015-01-01", "end": "2015-12-30", "member": "1000", "item": "whole milk"},
    )
    comparisons = []
    for values in scopes:
        prefix, params = BasketRepository.selection(BasketFilter.parse(values))
        expected = [dict(row) for row in conn.execute(
            prefix + "SELECT day AS date, COUNT(*) AS baskets FROM selected GROUP BY day ORDER BY day", params,
        )]
        dashboard = app.read("/api/analytics", values)
        total = sum(row["baskets"] for row in expected)
        if dashboard["daily"] != expected or dashboard["overview"]["baskets"] != total:
            raise ValueError(f"Date index and SQL disagree for {values}.")
        comparisons.append({
            "filters": values, "matched_dates": len(expected), "matched_baskets": total,
            "first_date": expected[0]["date"] if expected else None,
            "last_date": expected[-1]["date"] if expected else None,
        })
    return {"cases_matching_sql": len(comparisons), "comparisons": comparisons}


def main():
    root = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory() as directory:
        database = Path(directory) / "baskets.sqlite3"
        shutil.copyfile(root / "data/baskets.sqlite3", database)
        repo = BasketRepository(database)
        app = Dashboard(repo, None, 15, 8_000_000)
        with repo.connect() as conn:
            evidence = verify_graph_and_heap(repo, conn)
            evidence["date_tree"] = verify_date_ranges(app, conn)
    print(json.dumps(evidence, indent=2))


if __name__ == "__main__":
    main()
