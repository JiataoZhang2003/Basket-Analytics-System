"""Benchmark equivalent heap and tree operations on the supplied data."""

import json
import platform
import shutil
import sqlite3
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from basket.domain import BasketFilter, ItemGraph
from basket.repository import BasketRepository


def compare(operations, batch_size=25):
    """Verify identical results before measuring rotated batches."""
    outputs = [run() for run in operations.values()]
    if any(output != outputs[0] for output in outputs[1:]):
        raise AssertionError(f"Results diverged for {tuple(operations)}.")
    names = tuple(operations)
    timings = {name: [] for name in names}
    for trial in range(9):
        offset = trial % len(names)
        for name in names[offset:] + names[:offset]:
            run = operations[name]
            start = perf_counter_ns()
            for _ in range(batch_size):
                run()
            timings[name].append((perf_counter_ns() - start) / (batch_size * 1_000_000))
    return outputs[0], {name: round(median(samples), 5) for name, samples in timings.items()}


def rank_pairs(graph):
    def sort_pairs():
        pairs = ((a, b, count) for a, neighbours in graph.neighbors.items()
                 for b, count in neighbours.items() if a < b)
        return sorted(pairs, key=lambda row: (-row[2], row[0], row[1]))[:15]

    best, times = compare({"heap": lambda: graph.pairs(15), "full_sort": sort_pairs})
    return {"candidates": sum(map(len, graph.neighbors.values())) // 2,
            "k": 15, "leading_pair": best[0], "median_ms": times}


def rank_neighbours(graph):
    anchor, minimum, limit = "whole milk", 10, 5

    def sort_neighbours():
        return sorted(graph._scores(anchor, minimum),
                      key=lambda row: (-row["count"], row["item"]))[:limit]

    best, times = compare({"heap": lambda: graph.recommend(anchor, minimum, limit, "count"),
                           "full_sort": sort_neighbours})
    return {"anchor": anchor, "minimum_shared": minimum,
            "candidates": sum(1 for _ in graph._scores(anchor, minimum)),
            "k": limit, "ranked_products": [row["item"] for row in best], "median_ms": times}


def date_ranges(repo, conn, scoped_filters):
    revision = repo.state(conn)["revision"]
    prefix, parameters = repo.selection(scoped_filters)
    sql = prefix + "SELECT day AS date, COUNT(*) AS baskets FROM selected GROUP BY day ORDER BY day"

    def cached_tree():
        return repo.daily_activity(conn, scoped_filters, revision)

    def fresh_tree():
        repo._daily_snapshot = None
        return cached_tree()

    def indexed_sql():
        return [dict(row) for row in conn.execute(sql, parameters)]

    cached_tree()
    rows, times = compare({"cached_tree": cached_tree, "fresh_tree": fresh_tree, "indexed_sql": indexed_sql})
    return {"dates": len(rows), "baskets": sum(row["baskets"] for row in rows), "median_ms": times}


def main():
    database = Path(__file__).resolve().parent / "data/baskets.sqlite3"
    december = {"start": "2015-12-01", "end": "2015-12-30"}
    with TemporaryDirectory() as folder:
        copy = Path(folder) / database.name
        shutil.copyfile(database, copy)
        repo = BasketRepository(copy)
        with repo.connect() as conn:
            graph = ItemGraph(repo.grouped_items(conn, BasketFilter()))
            evidence = {
                "environment": {"python": platform.python_version(), "sqlite": sqlite3.sqlite_version},
                "method": "Median milliseconds per call across nine rotating batches of 25, after equality checks. "
                          "Ranking starts from a prebuilt graph. Fresh trees include grouping and construction "
                          "on an open connection.",
                "pair_top_k": rank_pairs(graph),
                "neighbour_top_k": rank_neighbours(graph),
                "december_all_products": date_ranges(repo, conn, BasketFilter(**december)),
                "december_whole_milk_size_two": date_ranges(
                    repo, conn, BasketFilter(item="whole milk", size=2, **december),
                ),
            }
    print(json.dumps(evidence, indent=2))


if __name__ == "__main__":
    main()
