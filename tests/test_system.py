import csv
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path

from basket.date_index import BasketDateIndex
from basket.domain import BasketFilter, ConflictError, CsvLoader, ItemGraph, ValidationError
from basket.repository import BasketRepository
from basket.web import Dashboard


HEADER = b"Member_number,Date,itemDescription\n"
SAMPLE = HEADER + (
    b"1,01-01-2015,A\n1,01-01-2015,a \n1,01-01-2015,B\n"
    b"2,01-01-2015,A\n2,01-01-2015,C\n1,02-01-2015,B\n1,02-01-2015,C\n"
)
ROOT = Path(__file__).resolve().parents[1]


class CleaningTests(unittest.TestCase):
    def setUp(self):
        self.loader = CsvLoader()

    def test_audit_reconciles_duplicates_and_normalisation(self):
        a = self.loader.read(SAMPLE).audit
        self.assertEqual((a["rows"], a["baskets"], a["basket_lines"], a["extra_rows"]), (7, 3, 6, 1))
        self.assertEqual(a["normalised_rows"], 7)

    def test_header_only_empty_file_and_incorrect_columns(self):
        for content in (b"", HEADER, b"member,date,item\n1,01-01-2015,a\n"):
            with self.subTest(content=content), self.assertRaises(ValidationError):
                self.loader.read(content)

    def test_invalid_date_missing_and_ragged_fields(self):
        content = HEADER + b"1,31-02-2015,a\n2,01-01-2015, \n3,01-01-2015\n"
        with self.assertRaisesRegex(ValidationError, "date: 1.*missing value: 1.*fields: 1"):
            self.loader.read(content)

    def test_strict_date_padding(self):
        with self.assertRaisesRegex(ValidationError, "invalid DD-MM-YYYY"):
            self.loader.read(HEADER + b"1,1-1-2015,a\n")

    def test_invalid_encoding_and_bad_quotation(self):
        for line in (b"1,01-01-2015,\xff", b'1,01-01-2015,"unfinished'):
            with self.subTest(line=line), self.assertRaises(ValidationError):
                self.loader.read(HEADER + line)

    def test_quoted_csv_and_preserved_member_identity(self):
        result = self.loader.read(b"\xef\xbb\xbf" + HEADER + b'001,29-02-2016," Tea, black "\n')
        self.assertEqual(result.baskets[("001", "2016-02-29")]["tea, black"], 1)

    def test_date_filter_order(self):
        with self.assertRaises(ValidationError):
            BasketFilter.parse({"start": "2015-02-01", "end": "2015-01-01"})


class GraphTests(unittest.TestCase):
    def test_weight_invariants_and_disconnected_vertices(self):
        graph = ItemGraph([["a", "a", "b"], ["a", "c"], ["b", "c"], ["d"]])
        self.assertEqual(graph.pairs(10), [("a", "b", 1), ("a", "c", 1), ("b", "c", 1)])
        self.assertEqual(graph.neighbors["a"]["b"], graph.neighbors["b"]["a"])
        self.assertNotIn("a", graph.neighbors["a"])
        self.assertEqual(graph.frequency["a"], 2)
        self.assertEqual(graph.bfs("a", 2), [("a", 0), ("b", 1), ("c", 1)])
        self.assertEqual(graph.bfs("d", 2), [("d", 0)])
        self.assertEqual(graph.bfs("unknown", 2), [])

    def test_bfs_depth_and_edge_threshold(self):
        graph = ItemGraph([["a", "b"], ["a", "b"], ["b", "c"], ["b", "c"], ["c", "d"]])
        self.assertEqual(graph.bfs("a", 1, 2), [("a", 0), ("b", 1)])
        self.assertEqual(graph.bfs("a", 5, 2), [("a", 0), ("b", 1), ("c", 2)])

    def test_scores_ties_and_rank_validation(self):
        graph = ItemGraph([["a", "b"], ["a", "c"], ["b"], ["b"]])
        b, c = graph.recommend("a", 1, 10, "count")
        self.assertEqual((b["item"], b["confidence"], b["support"]), ("b", 0.5, 0.25))
        self.assertAlmostEqual(b["lift"], 2 / 3)
        self.assertEqual(c["lift"], 2)
        self.assertEqual(graph.recommend("a", 1, 1, "lift")[0]["item"], "c")
        self.assertEqual(graph.recommend("a", 2, 10, "lift"), [])
        with self.assertRaises(ValidationError):
            graph.recommend("a", 1, 10, "unknown")

    def test_heap_truncation_preserves_ties_and_pair_order(self):
        graph = ItemGraph([["a", "d"], ["a", "c"], ["a", "b"], ["a", "e"], ["a", "e"]])
        for rank in ("count", "confidence", "lift"):
            with self.subTest(rank=rank):
                self.assertEqual([row["item"] for row in graph.recommend("a", 1, 2, rank)], ["e", "b"])
        self.assertEqual(graph.pairs(2), [("a", "e", 2), ("a", "b", 1)])
        self.assertEqual(graph.recommend("unknown", 1, 2, "count"), [])


class DateIndexTests(unittest.TestCase):
    def test_range_boundaries_order_and_empty_tree(self):
        rows = [("2015-01-01", 2), ("2015-01-03", 1), ("2015-01-06", 3)]
        tree = BasketDateIndex(rows)
        self.assertEqual(tree.between(), rows)
        self.assertEqual(tree.between("2015-01-01", "2015-01-03"), rows[:2])
        self.assertEqual(tree.between(end="2015-01-01"), rows[:1])
        self.assertEqual(tree.between(start="2015-01-06"), rows[-1:])
        self.assertEqual(tree.between("2015-01-06", "2015-01-06"), rows[-1:])
        self.assertEqual(tree.between("2015-01-04", "2015-01-05"), [])
        self.assertEqual(BasketDateIndex([]).between(), [])


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = BasketRepository(Path(self.temp.name) / "test.sqlite3")
        self.batch = CsvLoader().read(SAMPLE)
        self.repo.load(self.batch, "fixture.csv")
        self.app = Dashboard(self.repo, ROOT / "data/Supermarket_dataset_PAI.csv", 2, 8000000)

    def test_all_core_sql_queries(self):
        data = self.app.read("/api/analytics", {})
        self.assertEqual(data["overview"]["record_rows"], 7)
        self.assertEqual(data["overview"]["baskets"], 3)
        self.assertEqual(data["overview"]["members"], 2)
        self.assertEqual(data["overview"]["items"], 3)
        self.assertEqual(data["overview"]["basket_lines"], 6)
        self.assertEqual(data["featured"][0], {"item": "a", "baskets": 2, "record_rows": 3})
        self.assertEqual(len(data["least"]), 3)
        self.assertEqual(data["members"][0], {"member": "1", "baskets": 2})
        self.assertEqual(data["monthly"], [{"month": "2015-01", "baskets": 3}])
        self.assertEqual(data["sizes"], [{"size": 2, "baskets": 3}])
        self.assertEqual(data["repeat"], [{"member": "1", "item": "b", "purchase_days": 2}])

    def test_combined_filters_keep_whole_basket(self):
        values = {"member": "1", "item": " A ", "start": "2015-01-01", "end": "2015-01-01", "size": "2"}
        report = self.app.read("/api/sql", {**values, "query": "featured"})
        self.assertEqual([r["item"] for r in report["rows"]], ["a", "b"])
        self.assertEqual(report["parameters"], ["1", "2015-01-01", "2015-01-01", "a", 2])
        self.assertEqual(self.app.read("/api/graph", {**values, "anchor": "a"})["pairs"], [("a", "b", 1)])

    def test_daily_activity_honours_all_filters_and_reuses_date_index(self):
        scope = {"member": "1", "item": "b", "size": "2"}
        analytics = self.app.read("/api/analytics", scope)
        self.assertEqual(analytics["daily"], [{"date": "2015-01-01", "baskets": 1},
                                             {"date": "2015-01-02", "baskets": 1}])
        index = self.repo._daily_snapshot[1]
        narrowed = self.app.read("/api/analytics", {**scope, "start": "2015-01-02"})
        self.assertEqual(narrowed["daily"], analytics["daily"][1:])
        self.assertEqual(narrowed["overview"]["baskets"], 1)
        self.assertIs(self.repo._daily_snapshot[1], index)
        self.assertEqual(self.app.read("/api/analytics", {"member": "99"})["daily"], [])

    def test_daily_index_refreshes_after_create_update_delete_and_restore(self):
        def dates():
            return self.app.read("/api/analytics", {"member": "8"})["daily"]

        self.assertEqual(dates(), [])
        payload = {"member": "8", "date": "2015-02-01", "items": [["a", 1]], "revision": 1}
        basket_id = self.repo.save_basket(payload)
        self.assertEqual(dates(), [{"date": "2015-02-01", "baskets": 1}])
        self.repo.save_basket({**payload, "date": "2015-02-02", "revision": 2}, basket_id)
        self.assertEqual(dates(), [{"date": "2015-02-02", "baskets": 1}])
        self.repo.delete_basket(basket_id, 3)
        self.assertEqual(dates(), [])
        self.repo.save_basket({**payload, "revision": 4})
        self.assertEqual(dates(), [{"date": "2015-02-01", "baskets": 1}])
        self.repo.load(self.batch, "restored.csv", replace=True, revision=5)
        self.assertEqual(dates(), [])

    def test_empty_scope_and_invalid_report(self):
        empty = self.app.read("/api/analytics", {"member": "99"})
        self.assertEqual(empty["overview"]["record_rows"], 0)
        self.assertEqual(empty["featured"], [])
        sql = self.app.read("/api/sql", {"member": "99", "query": "overview"})
        self.assertEqual(sql["rows"], [empty["overview"]])
        with self.assertRaises(ValidationError):
            self.app.read("/api/sql", {"query": "other"})

    def test_pagination_and_export(self):
        first = self.app.read("/api/baskets", {})
        second = self.app.read("/api/baskets", {"page": "2"})
        self.assertEqual(len(first["baskets"]), 2)
        self.assertEqual(len(second["baskets"]), 1)
        self.assertEqual(first["total"], 3)
        self.assertEqual(self.app.read("/api/baskets", {"page": "99"})["page"], 2)
        content = self.app.read("/api/export", {"item": "a"})
        rows = list(csv.DictReader(io.StringIO(content.decode("utf-8-sig"))))
        self.assertEqual(len(rows), 4)
        self.assertEqual(sum(int(row["record_rows"]) for row in rows), 5)
        self.assertEqual({row["basket_key"] for row in rows}, {"1:2015-01-01", "2:2015-01-01"})

    def test_members_report_counts_days_and_rows_at_separate_grains(self):
        content = self.app.read("/api/member-export", {})
        rows = list(csv.DictReader(io.StringIO(content.decode("utf-8-sig"))))
        self.assertEqual(rows, [
            {"member": "1", "purchase_days": "2", "record_rows": "5"},
            {"member": "2", "purchase_days": "1", "record_rows": "2"},
        ])
        filtered = self.app.read("/api/member-export", {"item": "b", "size": "2"}).decode("utf-8-sig")
        self.assertEqual(list(csv.DictReader(io.StringIO(filtered))), rows[:1])

    def test_all_sql_exports_match_the_filtered_reports(self):
        headers = {
            "overview": "baskets,members,items,basket_lines,record_rows,first_date,last_date",
            "featured": "item,baskets,record_rows",
            "least": "item,baskets,record_rows",
            "members": "member,baskets",
            "member_activity": "member,purchase_days,record_rows",
            "monthly": "month,baskets",
            "sizes": "size,baskets",
            "repeat": "member,item,purchase_days",
        }
        filters = {"member": "1", "item": "b", "start": "2015-01-01", "end": "2015-01-02", "size": "2"}
        for query, header in headers.items():
            with self.subTest(query=query):
                values = {**filters, "query": query}
                report = self.app.read("/api/sql", values)["rows"]
                csv_data = self.app.read("/api/sql-export", values).decode("utf-8-sig")
                self.assertEqual(csv_data.splitlines()[0], header)
                self.assertEqual(list(csv.DictReader(io.StringIO(csv_data))), [
                    {key: "" if value is None else str(value) for key, value in row.items()} for row in report
                ])
        self.assertEqual(self.app.read("/api/sql-export", {**filters, "query": "member_activity"}),
                         self.app.read("/api/member-export", filters))

    def test_report_csv_keeps_empty_headers_and_protects_product_text(self):
        empty = self.app.read("/api/sql-export", {"query": "featured", "member": "99"})
        self.assertEqual(empty.decode("utf-8-sig").splitlines(), ["item,baskets,record_rows"])
        self.repo.save_basket({"member": "9", "date": "2015-02-02", "items": [["=1+2", 1]], "revision": 1})
        exported = self.app.read("/api/sql-export", {"query": "featured", "member": "9"})
        self.assertEqual(list(csv.DictReader(io.StringIO(exported.decode("utf-8-sig")))),
                         [{"item": "'=1+2", "baskets": "1", "record_rows": "1"}])
        with self.assertRaises(ValidationError):
            self.app.read("/api/sql-export", {"query": "unknown"})

    def test_basket_business_key_is_stable_when_database_is_rebuilt(self):
        history = self.app.read("/api/export", {"member": "1"}).decode("utf-8-sig")
        before = list(csv.DictReader(io.StringIO(history)))
        self.repo.load(self.batch, "fixture.csv", replace=True, revision=1)
        history = self.app.read("/api/export", {"member": "1"}).decode("utf-8-sig")
        after = list(csv.DictReader(io.StringIO(history)))
        self.assertEqual([row["basket_key"] for row in before], [row["basket_key"] for row in after])
        self.assertNotEqual([row["transaction_id"] for row in before], [row["transaction_id"] for row in after])

    def test_create_update_delete_and_activity(self):
        basket_id = self.repo.save_basket({"member": "8", "date": "2015-02-01", "items": [["Z", 2]], "revision": 1})
        self.assertEqual(self.app.read("/api/analytics", {})["overview"]["record_rows"], 9)
        self.repo.save_basket({"member": "9", "date": "2015-02-02", "items": [["Z", 3], ["a", 1]], "revision": 2},
                              basket_id)
        self.assertEqual(self.app.read("/api/analytics", {"member": "9"})["overview"]["record_rows"], 4)
        self.assertEqual(self.app.read("/api/graph", {"member": "9", "anchor": "a"})["pairs"], [("a", "z", 1)])
        self.repo.delete_basket(basket_id, 3)
        self.assertEqual(self.app.read("/api/analytics", {})["overview"]["baskets"], 3)
        self.assertNotIn("z", self.app.read("/api/state", {})["products"])
        self.assertEqual([r["action"] for r in self.app.read("/api/activity", {})],
                         ["Delete basket", "Update basket", "Create basket", "Import"])

    def test_conflict_stale_revision_and_duplicate_key(self):
        existing = self.app.read("/api/baskets", {"member": "1"})["baskets"][0]
        payload = {"member": "2", "date": "2015-01-01", "items": [["a", 1]], "revision": 1}
        with self.assertRaises(ConflictError):
            self.repo.save_basket(payload, existing["id"])
        with self.assertRaises(ConflictError):
            self.repo.delete_basket(existing["id"], 0)
        self.assertEqual(self.app.read("/api/state", {})["revision"], 1)

    def test_bad_edit_preserves_state(self):
        for items in ([], [["x", 0]], [["x", 1], ["X ", 1]], [["x", True]]):
            with self.subTest(items=items), self.assertRaises(ValidationError):
                self.repo.save_basket({"member": "1", "date": "2015-03-01", "items": items, "revision": 1})
        self.assertEqual(self.app.read("/api/state", {})["revision"], 1)

    def test_atomic_rollback_and_foreign_key(self):
        with self.assertRaises(sqlite3.IntegrityError), self.repo.connect(write=True) as conn:
            conn.execute("INSERT INTO members VALUES ('7')")
            conn.execute("INSERT INTO basket_items VALUES (999, 999, 1)")
        with self.repo.connect() as conn:
            self.assertIsNone(conn.execute("SELECT * FROM members WHERE member_number='7'").fetchone())

    def test_idempotent_load_preserves_edits_explicit_restore_replaces(self):
        self.repo.save_basket({"member": "9", "date": "2015-02-01", "items": [["z", 1]], "revision": 1})
        self.assertEqual(self.repo.load(self.batch, "fixture.csv")["status"], "unchanged")
        self.assertEqual(self.app.read("/api/analytics", {})["overview"]["baskets"], 4)
        with self.assertRaises(ConflictError):
            self.repo.load(self.batch, "fixture.csv", replace=True, revision=1)
        self.repo.load(self.batch, "fixture.csv", replace=True, revision=2)
        self.assertEqual(self.app.read("/api/analytics", {})["overview"]["baskets"], 3)

    def test_invalid_replacement_leaves_saved_data(self):
        with self.assertRaises(ValidationError):
            self.app.import_file(HEADER + b"5,bad,a", "invalid.csv", True, 1)
        self.assertEqual(self.app.read("/api/analytics", {})["overview"]["record_rows"], 7)
        self.assertEqual(self.app.read("/api/state", {})["revision"], 1)

    def test_apostrophe_is_bound_as_a_literal(self):
        self.repo.save_basket({"member": "9", "date": "2015-02-01", "items": [["chef's tea", 1]], "revision": 1})
        response = self.app.read("/api/sql", {"item": "chef's tea", "query": "featured"})
        self.assertEqual(response["rows"][0]["item"], "chef's tea")
        self.assertNotIn("chef's tea", response["sql"])
        self.assertEqual(response["parameters"], ["chef's tea"])


class ActualDataTests(unittest.TestCase):
    def test_actual_combined_filter_retains_full_basket_details(self):
        with tempfile.TemporaryDirectory() as directory:
            batch = CsvLoader().read((ROOT / "data/Supermarket_dataset_PAI.csv").read_bytes())
            repo = BasketRepository(Path(directory) / "test.sqlite3")
            repo.load(batch, "course data")
            app = Dashboard(repo, None, 15, 8000000)
            filters = {"item": "whole milk", "start": "2015-12-01", "end": "2015-12-30", "size": "2"}
            query = app.read("/api/sql", filters)
            self.assertEqual((query["rows"][0]["baskets"], query["rows"][0]["basket_lines"]), (46, 92))
            expected = {
                (member, day, item): count
                for (member, day), items in batch.baskets.items()
                if "2015-12-01" <= day <= "2015-12-30" and "whole milk" in items and len(items) == 2
                for item, count in items.items()
            }
            exported = app.read("/api/export", filters).decode("utf-8-sig")
            rows = list(csv.DictReader(io.StringIO(exported)))
            actual = {(r["member_number"], r["date"], r["item"]): int(r["record_rows"]) for r in rows}
            self.assertEqual(len(rows), 92)
            self.assertEqual(actual, expected)

    def test_actual_data_and_graph_against_independent_sql(self):
        with tempfile.TemporaryDirectory() as directory:
            batch = CsvLoader().read((ROOT / "data/Supermarket_dataset_PAI.csv").read_bytes())
            repo = BasketRepository(Path(directory) / "test.sqlite3")
            repo.load(batch, "course data")
            app = Dashboard(repo, None, 15, 8000000)
            summary = app.read("/api/analytics", {})["overview"]
            self.assertEqual((summary["record_rows"], summary["basket_lines"], summary["baskets"],
                              summary["members"], summary["items"]), (38765, 38006, 14963, 3898, 167))
            graph = app.read("/api/graph", {"anchor": "whole milk"})
            with repo.connect() as conn:
                pairs = conn.execute("""
                    SELECT COUNT(*) FROM basket_items a JOIN basket_items b USING(transaction_id)
                    JOIN items x ON a.item_id=x.item_id JOIN items y ON b.item_id=y.item_id
                    WHERE x.name=? AND y.name=?
                """, ("other vegetables", "whole milk")).fetchone()[0]
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(graph["pairs"][0], ("other vegetables", "whole milk", pairs))
            self.assertEqual(pairs, 222)
            self.assertEqual((graph["vertices"], graph["edges"]), (167, 6260))
            self.assertAlmostEqual(graph["recommendations"][0]["lift"], 0.76943047)


if __name__ == "__main__":
    unittest.main()
