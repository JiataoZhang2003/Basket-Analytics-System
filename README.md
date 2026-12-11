# Supermarket Basket Data Management and AI-Ready Analytics System

Basket Analytics is a local Python application for inspecting, filtering and editing historical supermarket baskets. It uses the supplied member, date and product data in SQLite. The application runs with the Python standard library and has no service or package dependencies.

## Run the application

Use Python 3.10 or later. From this directory, run the following commands.

    python run.py

Open http://127.0.0.1:8765 in your browser. The bundled database is already populated. Press Ctrl+C in the terminal to stop the server. Use a different port if needed.

    python run.py --port 8766

Use a separate database to experiment without editing the bundled copy.

    python run.py --database data/practice.sqlite3

Then use **Dataset & activity → Restore bundled dataset**. To build a new database from the command line instead, run:

    python run.py --database data/rebuilt.sqlite3 --import-csv data/Supermarket_dataset_PAI.csv

The browser and command-line import expect UTF-8 CSV with Member_number, Date and itemDescription. Paths in config.json resolve relative to that file. The initial database, source file, port, page size and upload limit are configurable. The server is intended for local, single-machine use.

## Use the workspace

| View | Operations |
|---|---|
| Overview | Compare basket counts, member activity and product frequencies. The basket size pie updates with the filters. Expand **Daily basket activity** for the dates and basket counts in the current selection. Export counts for every matching member. |
| Baskets | Page through saved baskets. Create, edit or delete a basket. Each item row includes its record-row count. |
| Item relationships | Compare common product pairs. Enter a product and choose a rank, minimum shared baskets and BFS depth. The network shows up to six ranked direct neighbours and uses thicker edges for more shared baskets. Inspect support, confidence and lift separately. |
| SQL reports | Run any of the eight reports for the current selection and download its CSV from Results. The member purchase-days report previews up to 25 matches and exports all matching members. CSV files keep their column headings when a report finds no rows. |
| Dataset & activity | Upload or restore a dataset, inspect the import audit, and review recorded import and CRUD activity. |

Filters combine with AND. The product filter selects entire baskets containing the specified product. Use the calendar button next to a date field or enter a date as YYYY-MM-DD. From and Through include their dates. Distinct items matches the number of different products per basket. To inspect a member's basket count, apply the member filter and view the Overview or Monthly Activity report. Export saves all matching basket-product lines, including the other products in a basket selected by product.

The product filter joins the unique product name to the item-to-basket index and then retrieves matching baskets. Reports and exports subsequently join all the lines of those baskets.

The basket CSV includes a business key in the form MEMBER:YYYY-MM-DD. This key survives a rebuild from the same CSV, while the numeric transaction ID serves as the database's internal key. The member CSV has one row per selected member, with purchase days and source record rows reported separately.

The import audit describes the last successful CSV import. Current analytics reflect working database edits. A matching file is a no-op in the default command-line import. Selecting an upload replacement or restoring the bundled dataset in the browser explicitly replaces the working copy. Invalid files leave it intact. Duplicate member-date keys during edits are rejected. Delete a basket as a whole to remove its last product.

## Data and method

The basket key is member number plus calendar date. The data cannot distinguish multiple checkout receipts for one member on the same day. Repeated product rows are aggregated into source_row_count. For edited baskets, this field describes the working record-row multiplicity entered by the user. It does not establish physical units sold. Item frequency charts use distinct basket presence. Each basket contributes at most one count to an item pair. Filters apply to both the graph and its frequency denominators, so relationship scores describe the selected subset. Use a broad date range without a product filter for a general market view.

The real data baseline is 38,765 record rows, 38,006 basket-product lines, 14,963 baskets, 3,898 members and 167 products. The 732 repeated combinations add 759 rows. The CSV contains neither prices nor sales values. In each offline recommendation evaluation, the rankings use only baskets before the respective cutoff of 1 October or 1 July 2015.

The browser calls the Python Dashboard, which composes a CsvLoader, BasketRepository and ItemGraph. The repository joins the four core tables along these relations.

    members 1 ── * transactions 1 ── * basket_items * ── 1 items
                    unique member and day   key is transaction and item

If an active filter makes the anchor appear in every selected basket, lift is 1 for every observed neighbour. Widen the filters for a broader comparison.

| Data structure | Application | Cost and trade-off |
|---|---|---|
| Weighted co-occurrence graph | Store shared-basket counts as edge weights and use BFS to explore qualifying links. | The graph uses O(V + E) storage for V vertices and E edges. BFS examines reachable vertices and edges, with extra sorting for stable display. |
| Bounded heap | Select the top k pairs and related products, preserving tie rules. | For m qualifying candidates and k at least 2, selection uses O(m log k) time and O(k) extra space. When k covers the candidates the entire result still needs ordering. |
| Balanced binary search tree | Each node holds one date and its basket count. The Overview range query includes both bounds and prunes out-of-range subtrees. | A snapshot for D dates takes O(D) time and space to build from grouped, sorted SQL rows. A lookup returning r dates costs O(log D + r). Changing just the date bounds can reuse the tree. A new data revision or member, product or size selection rebuilds the snapshot. |

## Project structure

| Path | Role |
|---|---|
| `run.py`, `config.json` | Application entry point and runtime defaults |
| `basket/domain.py` | CSV validation, filter parsing and the item co-occurrence graph |
| `basket/date_index.py` | Balanced binary search tree for the daily activity range |
| `basket/repository.py`, `basket/schema.sql` | SQLite storage, constraints, transactions and SQL reports |
| `basket/web.py`, `basket/static/` | HTTP routes, CSV downloads and browser user interface |
| `data/`, `tests/`, `evidence/` | Source CSV, ready-to-run SQLite database, tests and verification outputs |

## Tests and evidence

    python -m unittest discover -s tests -v

The suite checks CSV validation, exact counts, combined filters, pagination, export, SQL binding, CRUD, foreign keys, rollback, graph traversal, heap ties and date index boundaries and refreshes. The shipped database is checked for integrity and the automated tests import the real data into a temporary copy.

The optional browser test uses Node.js, Playwright and Microsoft Edge. If Playwright is already on Node's module path, run the second command directly. Set `BASKET_PYTHON` to the Python executable if needed.

    npm install --no-save --no-package-lock playwright
    node tests/browser_check.cjs

The browser test uses a temporary database. It exercises real upload, charts, SQL, all eight report CSV downloads, graph ranking, paging, insert, update, delete, invalid import and restore. It captures screenshots and writes the verification record to evidence.

    python build_evidence.py

The evidence builder expects the bundled database at its original import revision. It regenerates the cleaned and filtered CSVs, actual SQL outputs and JSON results. It checks the 46-basket and 92-line filter example against the source data and independently reconciles every graph edge in SQL.

| File | Contents |
|---|---|
| data/Supermarket_dataset_PAI.csv | Original source CSV |
| data/baskets.sqlite3 | Ready-to-run SQLite database |
| basket/schema.sql | Database schema and indexes |
| evidence/cleaned_basket_records.csv | Entire cleaned working dataset at original revision |
| evidence/sql_examples.txt | Executed SQL and bindings, the 46-basket summary, a filtered member report, three query plans and a CRUD trace on a temporary database |
| evidence/filtered_milk_december_size_two.csv | Verified 92-line export for whole milk, 1–30 December 2015 and exactly two distinct products |
| evidence/results.json | Full analytics, graph outputs, import audit and two time splits for recommendation evaluation |
| evidence/member_activity.csv | Purchase days and source record rows for each of the 3,898 members |
| evidence/01-overview.png through 07-member-sql.png | Captured browser screenshots, including the combined SQL filter and the member report preview |
| evidence/chart-*.png | Five chart images |
| evidence/unit-tests.txt and evidence/browser-tests.txt | Verification logs |
| evidence/reflection-evidence.json | SQL and graph counterexamples plus results from the two-cutoff threshold sensitivity check |
| evidence/algorithm-checks.json | Graph edges compared with SQL, heap Top-K compared with full sorting and date ranges compared with SQL |
| evidence/08-daily-date-range.png | Browser evidence of the daily search under the 46-basket filter |
| evidence/09-co-occurrence-network.png | Browser evidence of the whole-milk network and ranked neighbours |
| evidence/product-filter-comparison.json | Query plans, matching basket and line counts, and local benchmark timings for the previous and indexed queries |
| evidence/algorithm-performance.json | Matching outputs and local timings for heap versus full sort and cached or fresh date trees versus SQL |
| evidence/report-csv-checks.json | Browser checks that each report download matches the selected SQL result |
| evidence/sql-summary-46.csv | Summary report CSV for the combined filter, with 46 baskets and 92 basket lines |

To rerun comparisons of ranking and date search on a temporary copy of the bundled database:

    python check_algorithm_performance.py

To compare the product queries on the supplied database, including the exact basket IDs for all products:

    python check_product_filter_evidence.py

To rerun the three algorithm comparisons on a temporary copy of the supplied database:

    python check_algorithm_evidence.py

To repeat the SQL counterexamples and the threshold sensitivity check, run:

    python check_reflection_evidence.py

The results can be compared with the saved reflection evidence.
