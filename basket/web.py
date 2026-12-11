"""Local HTTP presentation layer with predefined SQL reports."""

import csv
import io
import json
import logging
import re
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

from .domain import BasketFilter, ConflictError, CsvLoader, ItemGraph, ValidationError, integer, item_key
from .repository import QUERIES

STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
}


def export_rows(rows, columns=("transaction_id", "member_number", "date", "item", "record_rows", "basket_key"),
                text_columns=("item",)):
    """Protect spreadsheet readers from treating free-text values as formulas."""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(columns)
    for row in rows:
        values = [row[field] for field in columns]
        for field in text_columns:
            index = columns.index(field)
            if values[index].startswith(("=", "+", "-", "@")):
                values[index] = "'" + values[index]
        writer.writerow(values)
    return buffer.getvalue().encode("utf-8-sig")


class Dashboard:
    def __init__(self, repo, default_csv, page_size, max_upload):
        self.repo = repo
        self.default_csv = default_csv
        self.page_size = page_size
        self.max_upload = max_upload
        self.loader = CsvLoader()

    def import_file(self, content, name, replace, revision):
        if len(content) > self.max_upload:
            raise ValidationError("CSV exceeds the configured upload limit.")
        return self.repo.load(self.loader.read(content), name, replace, revision)

    def read(self, path, values):
        repo = self.repo
        filters = BasketFilter.parse(values)
        with repo.connect() as conn:
            state = repo.state(conn)
            if path == "/api/state":
                products = conn.execute("""
                    SELECT name FROM items i WHERE EXISTS (
                        SELECT 1 FROM basket_items bi WHERE bi.item_id=i.item_id
                    ) ORDER BY name
                """)
                return {**state, "products": [r[0] for r in products]}
            if path == "/api/baskets":
                result = repo.page(conn, filters, integer(values.get("page", "1"), 1, 1000000, "Page"),
                                   self.page_size)
                return {**result, "revision": state["revision"]}
            if path == "/api/analytics":
                result = {key: repo.query(conn, filters, key)["rows"] for key in QUERIES if key != "member_activity"}
                result["overview"] = result["overview"][0]
                result["daily"] = repo.daily_activity(conn, filters, state["revision"])
                return result
            if path in {"/api/sql", "/api/sql-export", "/api/member-export"}:
                query = "member_activity" if path == "/api/member-export" else values.get("query", "overview")
                if query not in QUERIES:
                    raise ValidationError("Choose a listed report query.")
                if path == "/api/sql":
                    return repo.query(conn, filters, query)
                _, _, rows = repo.report_cursor(conn, filters, query)
                columns = tuple(column[0] for column in rows.description)
                return export_rows(rows, columns, ("item",) if "item" in columns else ())
            if path == "/api/activity":
                return [dict(row) for row in conn.execute("""
                    SELECT timestamp_utc, action, detail FROM activity ORDER BY event_id DESC LIMIT 100
                """)]
            if path == "/api/export":
                return export_rows(repo.rows(conn, filters))
            if path == "/api/graph":
                graph = ItemGraph(repo.grouped_items(conn, filters))
                item = item_key(values["anchor"]) if values.get("anchor") else ""
                minimum = integer(values.get("minimum", "1"), 1, 1000000, "Minimum shared baskets")
                depth = integer(values.get("depth", "2"), 0, 5, "BFS depth")
                limit = integer(values.get("limit", "10"), 1, 100, "Result limit")
                walk = graph.bfs(item, depth, minimum)
                edges = sum(map(len, graph.neighbors.values())) // 2
                return {
                    "vertices": len(graph.frequency), "edges": edges, "basket_count": graph.basket_count,
                    "pairs": graph.pairs(15), "anchor_baskets": graph.frequency[item],
                    "recommendations": graph.recommend(item, minimum, limit, values.get("rank", "count")),
                    "walk": walk, "anchor": item,
                }
        return None


def serve(repo, default_csv, port, page_size, max_upload):
    app = Dashboard(repo, default_csv, page_size, max_upload)

    class Handler(BaseHTTPRequestHandler):
        def send_content(self, status, content, mime, download=None):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            if download:
                self.send_header("Content-Disposition", f'attachment; filename="{download}"')
            self.end_headers()
            self.wfile.write(content)

        def send_json(self, status, value):
            self.send_content(status, json.dumps(value, ensure_ascii=False).encode("utf-8"), "application/json")

        def body(self, maximum):
            raw_length = self.headers.get("Content-Length", "")
            n = integer(raw_length, 0, maximum, "Request length")
            raw = self.rfile.read(n)
            if len(raw) != n:
                raise ValidationError("Request ended before all data was received.")
            return raw

        def handle_request(self, method):
            host = self.headers.get("Host")
            if host not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
                self.send_json(403, {"error": "Use the local dashboard address."})
                return
            path = urlsplit(self.path).path
            try:
                if method == "GET":
                    if path in STATIC:
                        file, mime = STATIC[path]
                        content = (Path(__file__).parent / "static" / file).read_bytes()
                        self.send_content(200, content, mime)
                        return
                    values = dict(parse_qsl(urlsplit(self.path).query, max_num_fields=25))
                    result = app.read(path, values)
                    if isinstance(result, bytes):
                        if path == "/api/sql-export":
                            query = values.get("query", "overview")
                            filename = ("member-activity.csv" if query == "member_activity"
                                        else "sql-" + query.replace("_", "-") + ".csv")
                        else:
                            filename = "member-activity.csv" if path == "/api/member-export" else "basket-records.csv"
                        self.send_content(200, result, "text/csv; charset=utf-8", filename)
                        return
                else:
                    origin = self.headers.get("Origin")
                    if (origin and origin != f"http://{host}") or self.headers.get("X-Basket-Request") != "1":
                        self.send_json(403, {"error": "Open the dashboard to make changes."})
                        return
                    result = self.change(path, method)
                if result is None:
                    self.send_json(404, {"error": "Page or action not found."})
                else:
                    self.send_json(200, result)
            except ConflictError as exc:
                self.send_json(409, {"error": str(exc)})
            except (ValidationError, UnicodeError, json.JSONDecodeError) as exc:
                self.send_json(400, {"error": str(exc)})
            except ValueError:
                self.send_json(400, {"error": "Invalid request parameters."})
            except FileNotFoundError:
                self.send_json(404, {"error": "The bundled dataset or page is unavailable."})
            except (sqlite3.Error, OSError):
                logging.exception("Dashboard request failed")
                self.send_json(500, {"error": "The operation could not be completed. See the server log."})

        def change(self, path, method):
            if path == "/api/upload" and method == "POST":
                name = unquote(self.headers.get("X-File-Name", "dataset.csv"))[:150]
                name = Path(name.replace("\\", "/")).name or "dataset.csv"
                revision = integer(self.headers.get("X-Revision", ""), 0, 999999999, "Revision")
                return app.import_file(self.body(max_upload), name, self.headers.get("X-Replace") == "1", revision)

            payload = json.loads(self.body(200000))
            if not isinstance(payload, dict):
                raise ValidationError("Request data must be an object.")
            if path == "/api/restore" and method == "POST":
                return app.import_file(default_csv.read_bytes(), default_csv.name, payload.get("replace") is True,
                                       payload.get("revision"))
            if path == "/api/baskets" and method == "POST":
                return {"id": repo.save_basket(payload)}

            match = re.fullmatch(r"/api/baskets/([0-9]{1,14})", path)
            if match:
                basket_id = int(match.group(1))
                if method == "PUT":
                    return {"id": repo.save_basket(payload, basket_id)}
                if method == "DELETE":
                    repo.delete_basket(basket_id, payload.get("revision"))
                    return {"deleted": basket_id}
            return None

        def do_GET(self):
            self.handle_request("GET")

        def do_POST(self):
            self.handle_request("POST")

        def do_PUT(self):
            self.handle_request("PUT")

        def do_DELETE(self):
            self.handle_request("DELETE")

    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        print(f"Basket Analytics is running at http://127.0.0.1:{port}", flush=True)
        server.serve_forever()
