// Optional browser verification. Requires Playwright and an installed Microsoft Edge.
const {chromium} = require("playwright");
const {spawn} = require("node:child_process");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");

const root = path.resolve(__dirname, "..");
const python = process.env.BASKET_PYTHON || "python";
const address = "http://127.0.0.1:18765";
const evidence = path.join(root, "evidence");

async function main() {
    const scratch = await fs.mkdtemp(path.join(os.tmpdir(), "basket-browser-"));
    const server = spawn(python, ["run.py", "--database", path.join(scratch, "test.sqlite3"), "--port", "18765"],
        {cwd: root, stdio: ["ignore", "pipe", "ignore"]});
    let browser;
    const checks = [];
    async function check(title, operation) {
        await operation();
        checks.push("PASS " + title);
        console.log(checks.at(-1));
    }
    try {
        await new Promise((resolve, reject) => {
            const deadline = setTimeout(() => reject(new Error("Server startup timed out")), 12000);
            server.stdout.on("data", chunk => {
                if (String(chunk).includes(address)) {
                    clearTimeout(deadline);
                    resolve();
                }
            });
            server.on("error", reject);
            server.on("exit", code => {
                clearTimeout(deadline);
                reject(new Error("Server stopped with code " + code));
            });
        });
        browser = await chromium.launch({channel: "msedge", headless: true, args: ["--disable-gpu"]});
        const page = await browser.newPage({viewport: {width: 1440, height: 1000}, deviceScaleFactor: 1.5, locale: "zh-CN"});
        const errors = [];
        page.on("pageerror", error => errors.push(error.message));
        page.on("dialog", dialog => dialog.accept());
        const nav = name => page.getByRole("navigation").getByRole("button", {name, exact: true}).click();
        const shown = text => page.getByText(text, {exact: true}).first().waitFor({state: "visible"});
        const sqlRow = values => page.waitForFunction(expected => {
            const cells = [...document.querySelectorAll("#sql-table tbody td")];
            return cells.length === expected.length && cells.every((cell, i) => cell.textContent === expected[i]);
        }, values);
        const screenshot = name => page.screenshot({path: path.join(evidence, name + ".png"), fullPage: true});
        await fs.mkdir(evidence, {recursive: true});

        await check("Launch empty database and import the bundled real CSV", async () => {
            await page.goto(address);
            await shown("No dataset imported");
            await nav("Dataset & activity");
            await shown("No file chosen");
            for (const name of ["start", "end"]) {
                assert.equal(await page.locator("#filters [name=" + name + "]").getAttribute("placeholder"), "YYYY-MM-DD");
            }
            const chooser = page.waitForEvent("filechooser");
            await page.getByRole("button", {name: "Choose file", exact: true}).click();
            await (await chooser).setFiles(path.join(root, "data", "Supermarket_dataset_PAI.csv"));
            assert.equal(await page.locator("#file-name").textContent(), "Supermarket_dataset_PAI.csv");
            await page.getByRole("button", {name: "Import CSV"}).click();
            await shown("Imported 38,765 record rows.");
            await shown("38,006");
            await screenshot("04-import-audit");
        });
        await check("Render five overview charts and update basket size shares with filters", async () => {
            await nav("Overview");
            await shown("14,963");
            await screenshot("01-overview");
            for (const id of ["monthly", "featured", "sizes", "size-share", "members"]) {
                const canvas = page.locator("#" + id);
                await canvas.evaluate(node => {
                    const pixels = node.getContext("2d").getImageData(0, 0, node.width, node.height).data;
                    let gold = 0;
                    for (let i = 0; i < pixels.length; i += 4) {
                        if (pixels[i] >= 170 && pixels[i] - pixels[i + 1] >= 20 &&
                            pixels[i + 1] - pixels[i + 2] >= 30) gold++;
                    }
                    if (gold < 100) throw new Error("Chart did not render gold data marks");
                });
                await canvas.locator(id === "size-share" ? "xpath=../.." : "..").screenshot({path: path.join(evidence, "chart-" + id + ".png")});
            }
            const shareValues = values => page.waitForFunction(expected => {
                const entries = [...document.querySelectorAll("#size-share-legend .size-share-value")];
                return entries.length === expected.length && entries.every((entry, i) => entry.textContent === expected[i]);
            }, values);
            await shareValues(["205 · 1.4%", "10,012 · 66.9%", "2,727 · 18.2%", "2,019 · 13.5%"]);
            await page.locator("#filters [name=size]").fill("2");
            await page.getByRole("button", {name: "Apply", exact: true}).click();
            await shareValues(["0 · 0%", "10,012 · 100%", "0 · 0%", "0 · 0%"]);
            await page.locator("#filters [name=member]").fill("99999");
            await page.getByRole("button", {name: "Apply", exact: true}).click();
            await shareValues(["0 · —", "0 · —", "0 · —", "0 · —"]);
            await page.getByRole("button", {name: "Reset", exact: true}).click();
            await shareValues(["205 · 1.4%", "10,012 · 66.9%", "2,727 · 18.2%", "2,019 · 13.5%"]);
        });
        await check("Preview member purchase days and record rows in SQL and export all matching members", async () => {
            await nav("SQL reports");
            await page.locator("#sql-form select").selectOption("member_activity");
            await page.getByRole("button", {name: "Run report"}).click();
            await shown("Showing 25 of 3,898 matching members.");
            assert.equal(await page.locator("#sql-table tbody tr").count(), 25);
            assert.deepEqual(await page.locator("#sql-table th").allTextContents(),
                ["member", "purchase days", "record rows"]);
            await page.screenshot({path: path.join(evidence, "07-member-sql.png")});
            const pending = page.waitForEvent("download");
            await page.locator("#sql").getByRole("link", {name: "Export all matching members"}).click();
            const download = await pending;
            assert.equal(download.suggestedFilename(), "member-activity.csv");
            const content = await fs.readFile(await download.path(), "utf8");
            const rows = content.trim().split(/\r?\n/);
            assert.equal(rows.shift().replace(/^\uFEFF/, ""), "member,purchase_days,record_rows");
            assert.equal(rows.length, 3898);
            const totals = rows.reduce(([days, records], row) => {
                const [, purchases, sourceRows] = row.split(",").map(Number);
                return [days + purchases, records + sourceRows];
            }, [0, 0]);
            assert.deepEqual(totals, [14963, 38765]);
            await page.locator("#filters [name=member]").fill("1000");
            await page.getByRole("button", {name: "Apply", exact: true}).click();
            await sqlRow(["1000", "5", "13"]);
            assert.equal(await page.locator("#sql-preview").isVisible(), false);
            await page.locator("#sql-form select").selectOption("overview");
            await page.getByRole("button", {name: "Reset", exact: true}).click();
            await sqlRow(["14963", "3898", "167", "38006", "38765", "2014-01-01", "2015-12-30"]);
        });
        await check("Combined filters agree across the basket list, SQL and the 92-line CSV", async () => {
            await nav("Baskets");
            await page.locator("#filters [name=item]").fill("whole milk");
            await page.locator("#filter-start").fill("2015-12-01");
            await page.locator("#filter-end").fill("2015-12-30");
            await page.locator("#filters [name=size]").fill("2");
            await page.getByRole("button", {name: "Apply", exact: true}).click();
            await shown("Page 1 of 4 · 46 baskets");
            const pending = page.waitForEvent("download");
            await page.getByRole("link", {name: "Export selection"}).click();
            const download = await pending;
            assert.equal(download.suggestedFilename(), "basket-records.csv");
            const rows = (await fs.readFile(await download.path(), "utf8")).trim().split(/\r?\n/);
            assert.equal(rows.shift().replace(/^\uFEFF/, ""),
                "transaction_id,member_number,date,item,record_rows,basket_key");
            assert.equal(rows.length, 92);
            const linesByBasket = new Map();
            for (const row of rows) {
                const key = row.slice(row.lastIndexOf(",") + 1);
                linesByBasket.set(key, (linesByBasket.get(key) || 0) + 1);
            }
            assert.equal(linesByBasket.size, 46);
            assert.ok([...linesByBasket.values()].every(count => count === 2));

            await nav("SQL reports");
            await sqlRow(["46", "46", "32", "92", "92", "2015-12-01", "2015-12-29"]);
            assert.equal(await page.locator("#sql pre, #sql #parameters").count(), 0);
            await screenshot("03-sql-report");
            await page.getByRole("button", {name: "Reset", exact: true}).click();
            await page.locator("#filters [name=member]").fill("99999");
            await page.getByRole("button", {name: "Apply", exact: true}).click();
            await sqlRow(["0", "0", "0", "0", "0", "—", "—"]);
            await page.getByRole("button", {name: "Reset", exact: true}).click();
        });
        await check("Daily activity tree applies inclusive ranges and agrees with the basket total", async () => {
            await nav("Overview");
            await page.locator("#filters [name=item]").fill("whole milk");
            await page.locator("#filters [name=size]").fill("2");
            await page.locator("#filter-start").fill("2015-12-01");
            await page.locator("#filter-end").fill("2015-12-30");
            await page.getByRole("button", {name: "Apply", exact: true}).click();
            const panel = page.locator("#daily-activity");
            await panel.locator("summary").click();
            await page.getByText(/Active dates \d+ · Baskets 46/).waitFor();
            const rows = await panel.locator("tbody tr").evaluateAll(trs =>
                trs.map(tr => [tr.cells[0].textContent, Number(tr.cells[1].textContent)]));
            assert.equal(rows[0][0], "2015-12-01");
            assert.equal(rows.at(-1)[0], "2015-12-29");
            assert.equal(rows.reduce((sum, row) => sum + row[1], 0), 46);
            await panel.screenshot({path: path.join(evidence, "08-daily-date-range.png")});
            await page.locator("#filter-end").fill("2015-12-01");
            await page.getByRole("button", {name: "Apply", exact: true}).click();
            await shown("Active dates 1 · Baskets " + rows[0][1]);
            assert.equal(await panel.locator("tbody tr").count(), 1);
            await panel.locator("summary").click();
            await page.getByRole("button", {name: "Reset", exact: true}).click();
        });
        await check("Graph pair counts, ranked recommendation and BFS", async () => {
            await nav("Item relationships");
            await page.getByLabel("Starting product").fill("whole milk");
            await page.getByRole("button", {name: "Explore", exact: true}).click();
            await shown("whole milk appears in 2,363 selected baskets.");
            await shown("0.769");
            assert.ok((await page.locator("#walk").textContent()).includes("Depth 1"));
            await screenshot("02-item-relationships");
            await page.locator("#graph-form [name=rank]").selectOption("lift");
            await page.getByRole("button", {name: "Explore", exact: true}).click();
            await page.waitForFunction(() => document.querySelector("#recommendations tbody tr td").textContent !== "other vegetables");
            await page.locator("#filters [name=item]").fill("whole milk");
            await page.getByRole("button", {name: "Apply", exact: true}).click();
            await page.getByText(/lift equals 1 for its neighbours/).waitFor({state: "visible"});
            await page.getByRole("button", {name: "Reset", exact: true}).click();
            await page.getByText(/lift equals 1 for its neighbours/).waitFor({state: "hidden"});
        });
        await check("Co-occurrence network renders ranked edges and handles an empty threshold", async () => {
            await page.locator("#graph-form [name=rank]").selectOption("count");
            await page.getByRole("button", {name: "Explore", exact: true}).click();
            const network = page.getByRole("img", {
                name: /Co-occurrence network for whole milk.*1\. other vegetables, 222 shared baskets.*6\. tropical fruit, 123 shared baskets/,
            });
            await network.waitFor({state: "visible"});
            await network.evaluate(canvas => {
                const {width, height} = canvas;
                const x = Math.floor(width / 2);
                const y = Math.floor(height / 2 - 22 * window.devicePixelRatio);
                const pixel = canvas.getContext("2d").getImageData(x, y, 1, 1).data;
                if (pixel[3] !== 255 || pixel[0] < 180 || pixel[0] <= pixel[2]) {
                    throw new Error("Network did not draw its highlighted starting product");
                }
            });
            await page.locator("#co-occurrence-network").screenshot({path: path.join(evidence, "09-co-occurrence-network.png")});
            const minimum = page.locator("#graph-form [name=minimum]");
            await minimum.fill("10000");
            await page.getByRole("button", {name: "Explore", exact: true}).click();
            await shown("No direct neighbours meet the current filters and threshold.");
            await page.locator("#network-canvas").waitFor({state: "hidden"});
            await minimum.fill("10");
            await page.getByRole("button", {name: "Explore", exact: true}).click();
            await network.waitFor({state: "visible"});
        });
        await check("Create, update, filter and delete a basket through the UI", async () => {
            await nav("Baskets");
            await page.getByText(/Page 1 of .*14,963 baskets/).waitFor();
            await page.locator("#filters [name=start]").fill("2015-02-31");
            await page.getByRole("button", {name: "Apply", exact: true}).click();
            await shown("Enter valid From and Through dates in YYYY-MM-DD format.");
            await page.getByRole("button", {name: "Reset", exact: true}).click();
            await page.getByRole("button", {name: "Next", exact: true}).click();
            await page.getByText(/Page 2 of/).waitFor();
            await page.locator("#filters [name=member]").fill("99999");
            await page.getByRole("button", {name: "Apply", exact: true}).click();
            await page.locator("#basket-table").getByText("No records match this selection.", {exact: true}).waitFor();
            await page.getByRole("button", {name: "New basket", exact: true}).click();
            const editor = page.locator("#editor-form");
            await editor.locator("[name=member]").fill("99999");
            assert.equal(await editor.locator("[name=date]").getAttribute("placeholder"), "YYYY-MM-DD");
            await editor.locator("[name=date]").fill("30-12-2015");
            await editor.getByLabel("Product name").fill("Whole Milk");
            await editor.getByRole("button", {name: "Save basket"}).click();
            await shown("Enter a valid basket date in YYYY-MM-DD format.");
            await page.getByRole("button", {name: "Open basket date calendar"}).click();
            const calendar = page.getByRole("dialog", {name: "Choose a date"});
            await calendar.getByRole("button", {name: "Previous month"}).click();
            await calendar.getByRole("button", {name: "November 30, 2015", exact: true}).waitFor();
            await calendar.getByLabel("Month", {exact: true}).selectOption({label: "December"});
            await calendar.getByRole("button", {name: "December 30, 2015", exact: true}).click();
            assert.equal(await editor.locator("[name=date]").inputValue(), "2015-12-30");
            await editor.getByRole("button", {name: "Add product"}).click();
            await editor.getByLabel("Product name").nth(1).fill("Tea");
            await editor.getByRole("button", {name: "Save basket"}).click();
            await shown("Basket saved.");
            await shown("tea, whole milk");
            await page.locator("#filters [name=item]").fill("whole milk");
            await page.getByRole("button", {name: "Open From calendar"}).click();
            await calendar.getByRole("button", {name: "December 30, 2015", exact: true}).click();
            assert.equal(await page.locator("#filter-start").inputValue(), "2015-12-30");
            await page.getByRole("button", {name: "Open Through calendar"}).click();
            await calendar.getByRole("button", {name: "December 30, 2015", exact: true}).press("ArrowLeft");
            await calendar.getByRole("button", {name: "December 29, 2015", exact: true}).press("ArrowRight");
            await calendar.getByRole("button", {name: "December 30, 2015", exact: true}).press("Enter");
            assert.equal(await page.locator("#filter-end").inputValue(), "2015-12-30");
            await page.locator("#filters [name=size]").fill("2");
            await page.getByRole("button", {name: "Apply", exact: true}).click();
            await page.getByText(/Distinct items: 2/).waitFor();
            await shown("tea, whole milk");
            await page.getByRole("button", {name: "Edit", exact: true}).click();
            await editor.getByLabel("Record rows").first().fill("3");
            await editor.getByRole("button", {name: "Save basket"}).click();
            await shown("tea × 3, whole milk");
            await screenshot("05-basket-crud");
            await page.getByRole("button", {name: "Delete", exact: true}).click();
            await shown("Basket deleted.");
            await page.locator("#basket-table").getByText("No records match this selection.", {exact: true}).waitFor();
            await page.getByRole("button", {name: "Reset", exact: true}).click();
        });
        await check("Reject invalid replacement, keep database, restore and inspect activity", async () => {
            await nav("Dataset & activity");
            await page.locator("#file").setInputFiles({name: "invalid.csv", mimeType: "text/csv",
                buffer: Buffer.from("Member_number,Date,itemDescription\n1,31-02-2015,milk")});
            await page.getByRole("button", {name: "Import CSV"}).click();
            await page.getByRole("status").filter({hasText: "Import rejected"}).waitFor();
            await shown("Create basket");
            await shown("Update basket");
            await shown("Delete basket");
            await screenshot("06-crud-activity");
            await nav("Overview");
            await shown("14,963");
            await nav("Dataset & activity");
            await page.getByRole("button", {name: "Restore bundled dataset"}).click();
            await shown("Bundled dataset loaded.");
            await shown("Refresh");
            await nav("Overview");
            await shown("14,963");
        });
        await check("Download all eight SQL reports under the same combined filters", async () => {
            await nav("SQL reports");
            await page.locator("#filters [name=item]").fill("whole milk");
            await page.locator("#filter-start").fill("2015-12-01");
            await page.locator("#filter-end").fill("2015-12-30");
            await page.locator("#filters [name=size]").fill("2");
            await page.getByRole("button", {name: "Apply", exact: true}).click();
            await sqlRow(["46", "46", "32", "92", "92", "2015-12-01", "2015-12-29"]);
            const reports = {
                overview: "baskets,members,items,basket_lines,record_rows,first_date,last_date",
                featured: "item,baskets,record_rows", least: "item,baskets,record_rows",
                members: "member,baskets", member_activity: "member,purchase_days,record_rows",
                monthly: "month,baskets", sizes: "size,baskets", repeat: "member,item,purchase_days",
            };
            const csvCell = value => {
                const text = String(value ?? "");
                return /[",\r\n]/.test(text) ? '"' + text.replaceAll('"', '""') + '"' : text;
            };
            const checks = {};
            for (const [query, header] of Object.entries(reports)) {
                await page.locator("#sql-form select").selectOption(query);
                const pendingResult = page.waitForResponse(response => {
                    const requestUrl = new URL(response.url());
                    return requestUrl.pathname === "/api/sql" && requestUrl.searchParams.get("query") === query;
                });
                await page.getByRole("button", {name: "Run report"}).click();
                const {rows} = await (await pendingResult).json();
                const link = page.locator("#sql-download");
                await page.waitForFunction(value => {
                    const link = document.getElementById("sql-download");
                    return !link.hidden && new URL(link.href).searchParams.get("query") === value;
                }, query);
                const pendingDownload = page.waitForEvent("download");
                await link.click();
                const download = await pendingDownload;
                const filename = query === "member_activity" ? "member-activity.csv" :
                    "sql-" + query.replaceAll("_", "-") + ".csv";
                assert.equal(download.suggestedFilename(), filename);
                const data = await fs.readFile(await download.path(), "utf8");
                const columns = header.split(",");
                const expected = "\uFEFF" + [header, ...rows.map(row =>
                    columns.map(column => csvCell(row[column])).join(","))].join("\r\n") + "\r\n";
                assert.equal(data, expected);
                checks[query] = {filename, rows: rows.length, matches_sql: true};
                if (query === "overview") {
                    await fs.writeFile(path.join(evidence, "sql-summary-46.csv"), data);
                    await screenshot("03-sql-report");
                }
            }
            await fs.writeFile(path.join(evidence, "report-csv-checks.json"), JSON.stringify({
                filters: {item: "whole milk", start: "2015-12-01", end: "2015-12-30", size: 2},
                reports: checks,
            }, null, 2) + "\n");
            await page.locator("#sql-form select").selectOption("overview");
            await page.getByRole("button", {name: "Reset", exact: true}).click();
            await nav("Overview");
            await shown("14,963");
        });
        await check("Narrow viewport can display the overview and no script errors occurred", async () => {
            await page.setViewportSize({width: 390, height: 844});
            assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
            assert.deepEqual(errors, []);
        });
        await fs.writeFile(path.join(evidence, "browser-tests.txt"), checks.join("\n") + "\n");
    } finally {
        await browser?.close();
        const finished = new Promise(resolve => server.once("exit", resolve));
        if (server.exitCode === null && server.signalCode === null) {
            server.kill();
            await finished;
        }
        await fs.rm(scratch, {recursive: true, force: true});
    }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
