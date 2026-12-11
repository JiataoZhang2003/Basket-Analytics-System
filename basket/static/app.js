"use strict";

const $ = id => document.getElementById(id);
const format = value => Number(value).toLocaleString("en-GB");
const sizeSharePercent = new Intl.NumberFormat("en-GB", {style: "percent", maximumFractionDigits: 1});
const sizeGroups = [
    ["1 product", "--size-one"], ["2 products", "--size-two"],
    ["3 products", "--size-three"], ["4+ products", "--size-four-plus"],
];
const filterForm = $("filters");
let filters = new URLSearchParams();
let state = {revision: 0};
let panel = "overview";
let currentPage = 1;
let basketPage;
let editing;
let drawList = [];
let networkData;
let viewVersion = 0;

function element(tag, value, className) {
    const node = document.createElement(tag);
    if (value !== undefined) node.textContent = value;
    if (className) node.className = className;
    return node;
}

function table(id, columns, rows, empty = "No records match this selection.") {
    const root = $(id);
    if (!rows.length) {
        root.replaceChildren(element("p", empty));
        return;
    }
    const result = element("table");
    const headings = result.createTHead().insertRow();
    columns.forEach(title => headings.append(element("th", title)));
    const body = result.createTBody();
    rows.forEach(values => {
        const row = body.insertRow();
        values.forEach(value => {
            const cell = row.insertCell();
            if (value instanceof Node) cell.append(value);
            else cell.textContent = value ?? "—";
        });
    });
    root.replaceChildren(result);
}

async function request(path, options) {
    const res = await fetch(path, options);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "The request failed.");
    return data;
}

function url(path, additional = {}) {
    const params = new URLSearchParams(filters);
    Object.entries(additional).forEach(([key, value]) => params.set(key, value));
    return path + "?" + params.toString();
}

function notice(message, isError = false) {
    $("notice").textContent = message;
    $("notice").className = isError ? "error" : "";
}

function validDate(value) {
    if (!/^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(value) || value.startsWith("0000-")) return false;
    const day = new Date(value + "T00:00:00Z");
    return Number.isFinite(day.getTime()) && day.toISOString().slice(0, 10) === value;
}

function setupCalendar() {
    const dialog = $("date-calendar");
    const month = $("calendar-month");
    const year = $("calendar-year");
    const days = $("calendar-days");
    const previous = $("previous-month");
    const next = $("next-month");
    const monthNames = new Intl.DateTimeFormat("en", {month: "long", timeZone: "UTC"});
    const dateLabels = new Intl.DateTimeFormat("en", {dateStyle: "long", timeZone: "UTC"});
    let input;
    let active;

    function utc(y, m, d) {
        const value = new Date(0);
        value.setUTCFullYear(y, m, d);
        return value;
    }

    function render(day) {
        active = day;
        const y = day.getUTCFullYear(), m = day.getUTCMonth();
        month.value = m;
        year.value = y;
        previous.disabled = y === 1 && m === 0;
        next.disabled = y === 9999 && m === 11;
        const first = utc(y, m, 1);
        const offset = (first.getUTCDay() + 6) % 7;
        const last = utc(y, m + 1, 0).getUTCDate();
        days.replaceChildren();
        for (let i = 0; i < offset; i++) days.append(element("span"));
        for (let d = 1; d <= last; d++) {
            const date = utc(y, m, d);
            const value = date.toISOString().slice(0, 10);
            const button = element("button", d);
            button.type = "button";
            button.dataset.day = d;
            button.tabIndex = d === day.getUTCDate() ? 0 : -1;
            button.setAttribute("aria-label", dateLabels.format(date));
            button.setAttribute("aria-pressed", String(value === input.value.trim()));
            button.onclick = () => {
                input.value = value;
                dialog.close();
                input.focus();
            };
            days.append(button);
        }
    }

    function shiftMonth(offset) {
        render(utc(active.getUTCFullYear(), active.getUTCMonth() + offset, 1));
    }

    for (let i = 0; i < 12; i++) {
        const option = element("option", monthNames.format(utc(2000, i, 1)));
        option.value = i;
        month.append(option);
    }
    month.onchange = () => render(utc(active.getUTCFullYear(), Number(month.value), 1));
    year.onchange = () => {
        const number = Number(year.value);
        if (Number.isInteger(number) && number >= 1 && number <= 9999) {
            render(utc(number, active.getUTCMonth(), 1));
        } else {
            year.value = active.getUTCFullYear();
        }
    };
    year.onkeydown = event => {
        if (event.key === "Enter") {
            event.preventDefault();
            year.blur();
            days.querySelector("[tabindex='0']").focus();
        }
    };
    previous.onclick = () => shiftMonth(-1);
    next.onclick = () => shiftMonth(1);
    $("cancel-calendar").onclick = () => dialog.close();
    days.onkeydown = event => {
        const shifts = {ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7};
        if (!event.target.matches("[data-day]") || !Object.hasOwn(shifts, event.key)) return;
        event.preventDefault();
        const date = utc(active.getUTCFullYear(), active.getUTCMonth(),
            Number(event.target.dataset.day) + shifts[event.key]);
        if (date.getUTCFullYear() < 1 || date.getUTCFullYear() > 9999) return;
        render(date);
        days.querySelector("[tabindex='0']").focus();
    };

    document.querySelectorAll("[data-calendar]").forEach(trigger => {
        trigger.onclick = () => {
            input = $(trigger.dataset.calendar);
            const current = input.value.trim();
            const fallback = state.import_audit?.end;
            const today = new Date();
            const day = validDate(current) ? new Date(current + "T00:00:00Z")
                : fallback && validDate(fallback) ? new Date(fallback + "T00:00:00Z")
                    : utc(today.getFullYear(), today.getMonth(), today.getDate());
            render(day);
            dialog.showModal();
            days.querySelector("[tabindex='0']").focus();
        };
    });
}

async function mutation(path, method, data) {
    return request(path, {
        method,
        headers: {"Content-Type": "application/json", "X-Basket-Request": "1"},
        body: JSON.stringify(data),
    });
}

async function loadState() {
    state = await request("/api/state");
    $("source").textContent = state.source_name || "No dataset imported";
    const options = state.products.map(product => {
        const option = element("option");
        option.value = product;
        return option;
    });
    $("products").replaceChildren(...options);
}

function draw(id, rows, key, kind) {
    const canvas = $(id);
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    if (!width) return;
    const scale = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
    const ctx = canvas.getContext("2d");
    ctx.scale(scale, scale);
    const theme = getComputedStyle(canvas);
    const color = name => theme.getPropertyValue(name).trim();
    const accent = color("--gold");
    const axis = color("--muted");
    ctx.fillStyle = color("--surface");
    ctx.fillRect(0, 0, width, height);
    ctx.font = "12px Segoe UI, sans-serif";
    ctx.fillStyle = axis;
    if (!rows.length) {
        ctx.fillText("No data for these filters", 10, 24);
        return;
    }
    if (kind === "pie") {
        const total = rows.reduce((sum, row) => sum + row.baskets, 0);
        const x = width / 2, y = height / 2;
        const radius = Math.max(0, Math.min(x, y) - 6);
        let start = -Math.PI / 2;
        for (const row of rows) {
            const end = start + 2 * Math.PI * row.baskets / total;
            ctx.beginPath();
            if (row.baskets < total) ctx.moveTo(x, y);
            ctx.arc(x, y, radius, start, end);
            ctx.closePath();
            ctx.fillStyle = color(row.color);
            ctx.fill();
            start = end;
        }
        return;
    }
    const max = Math.max(1, ...rows.map(row => row.baskets));
    if (kind === "bar") {
        const margin = Math.min(144, width * 0.43);
        const inner = width - margin - 46;
        const step = Math.min(35, (height - 14) / rows.length);
        rows.forEach((row, index) => {
            const y = 7 + index * step;
            let label = String(row[key]);
            while (label.length > 3 && ctx.measureText(label).width > margin - 12) {
                label = label.slice(0, -2) + "…";
            }
            ctx.fillStyle = axis;
            ctx.fillText(label, 0, y + step * .73);
            const bar = Math.max(1, row.baskets / max * inner);
            ctx.fillStyle = index === 0 ? accent : color("--chart-bar");
            ctx.fillRect(margin, y, bar, step * .68);
            ctx.fillStyle = color("--ink");
            ctx.fillText(format(row.baskets), margin + bar + 5, y + step * .64);
        });
        return;
    }
    const left = 51, right = width - 13, top = 14, bottom = height - 27;
    for (let i = 0; i <= 4; i++) {
        const y = bottom - (bottom - top) * i / 4;
        ctx.strokeStyle = color("--chart-grid");
        ctx.beginPath();
        ctx.moveTo(left, y);
        ctx.lineTo(right, y);
        ctx.stroke();
        ctx.fillStyle = axis;
        ctx.fillText(format(Math.round(max * i / 4)), 0, y + 4);
    }
    const monthNumber = value => Number(value.slice(0, 4)) * 12 + Number(value.slice(5, 7));
    const offsets = kind === "line" ? rows.map(row => monthNumber(row.month) - monthNumber(rows[0].month)) :
        rows.map((_, index) => index);
    const span = offsets.at(-1) + 1;
    const step = (right - left) / span;
    const ticks = kind === "line" ? Math.max(1, Math.ceil(span / Math.max(2, Math.floor(width / 85)))) : Math.max(1, Math.ceil(span / 12));
    const x = index => left + step * (offsets[index] + .5);
    const y = index => bottom - (bottom - top) * rows[index].baskets / max;
    if (kind === "line") {
        ctx.strokeStyle = accent;
        ctx.lineWidth = 2.5;
        ctx.beginPath();
        rows.forEach((row, i) => {
            if (i === 0 || offsets[i] > offsets[i - 1] + 1) ctx.moveTo(x(i), y(i));
            else ctx.lineTo(x(i), y(i));
        });
        ctx.stroke();
    }
    let lastTick = -ticks;
    rows.forEach((row, i) => {
        ctx.fillStyle = accent;
        if (kind === "line") {
            ctx.beginPath();
            ctx.arc(x(i), y(i), 3, 0, Math.PI * 2);
            ctx.fill();
        } else {
            ctx.fillRect(x(i) - step * .34, y(i), step * .68, bottom - y(i));
        }
        if (offsets[i] - lastTick >= ticks) {
            lastTick = offsets[i];
            ctx.fillStyle = axis;
            const label = String(row[key]);
            ctx.fillText(label, Math.max(left, Math.min(x(i) - ctx.measureText(label).width / 2, right - 40)), bottom + 18);
        }
    });
}

async function overview(version) {
    const data = await request(url("/api/analytics"));
    if (version !== viewVersion) return;
    const summary = data.overview;
    $("date-span").textContent = summary.first_date ?
        summary.first_date + " to " + summary.last_date : "No baskets in this selection";
    const metrics = [
        ["Shopping baskets", summary.baskets], ["Members", summary.members],
        ["Distinct products", summary.items], ["Record rows", summary.record_rows],
        ["Basket-product lines", summary.basket_lines],
    ];
    $("metrics").replaceChildren(...metrics.map(([label, value]) => {
        const card = element("div", undefined, "metric");
        card.append(element("b", format(value)), element("span", label));
        return card;
    }));
    const shares = sizeGroups.map(([label, color]) => ({label, color, baskets: 0}));
    for (const row of data.sizes) shares[Math.min(row.size, 4) - 1].baskets += row.baskets;
    $("size-share-legend").replaceChildren(...shares.map(({label, color, baskets}) => {
        const item = element("li");
        const marker = element("span", undefined, "size-share-marker");
        marker.style.color = `var(${color})`;
        const share = summary.baskets ? sizeSharePercent.format(baskets / summary.baskets) : "—";
        item.append(marker, element("b", label), element("span", `${format(baskets)} · ${share}`, "size-share-value"));
        return item;
    }));
    drawList = [
        ["monthly", data.monthly, "month", "line"], ["featured", data.featured, "item", "bar"],
        ["sizes", data.sizes, "size", "column"], ["size-share", shares.filter(row => row.baskets > 0), "label", "pie"],
        ["members", data.members, "member", "bar"],
    ];
    drawList.forEach(args => draw(...args));
    table("least-table", ["Product", "Baskets", "Record rows"],
        data.least.map(r => [r.item, format(r.baskets), format(r.record_rows)]));
    table("repeat-table", ["Member", "Product", "Purchase days"],
        data.repeat.map(r => [r.member, r.item, format(r.purchase_days)]));
    $("daily-summary").textContent = "Active dates " + format(data.daily.length)
        + " · Baskets " + format(summary.baskets);
    table("daily-table", ["Date", "Baskets"], data.daily.map(row => [row.date, format(row.baskets)]));
}

async function baskets(version) {
    const data = await request(url("/api/baskets", {page: currentPage}));
    if (version !== viewVersion) return;
    basketPage = data;
    currentPage = data.page;
    const rows = data.baskets.map(record => {
        const controls = element("div", undefined, "actions");
        const edit = element("button", "Edit");
        const remove = element("button", "Delete");
        const revision = data.revision;
        edit.onclick = () => editBasket(record, revision);
        remove.onclick = () => deleteBasket(record, revision);
        controls.append(edit, remove);
        return [record.member, record.date,
            record.items.map(([name, count]) => count === 1 ? name : name + " × " + count).join(", "),
            controls];
    });
    table("basket-table", ["Member", "Basket date", "Products", "Actions"], rows);
    const pages = Math.max(1, Math.ceil(data.total / data.page_size));
    $("page-label").textContent = "Page " + data.page + " of " + pages + " · " + format(data.total) + " baskets";
    $("prev").disabled = data.page <= 1;
    $("next").disabled = data.page >= pages;
}

function drawNetwork() {
    const canvas = $("network-canvas");
    const width = canvas.clientWidth;
    if (!width || !networkData?.neighbours.length) return;
    const height = canvas.clientHeight;
    const scale = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
    const ctx = canvas.getContext("2d");
    const theme = getComputedStyle(canvas);
    const color = name => theme.getPropertyValue(name).trim();
    ctx.scale(scale, scale);
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    const boxWidth = Math.min(224, width * 0.29);
    const boxHeight = 58;
    const centerX = width / 2;
    const centerY = height / 2;
    const maximum = Math.max(...networkData.neighbours.map(row => row.count));

    const nodes = networkData.neighbours.map((row, index) => {
        const side = index % 2;
        const columnRows = Math.ceil((networkData.neighbours.length - side) / 2);
        const inset = boxWidth / 2 + 3;
        return {
            x: side ? width - inset : inset,
            y: height * (Math.floor(index / 2) + 1) / (columnRows + 1),
            side, name: row.item, rank: index + 1, count: row.count,
        };
    });

    ctx.strokeStyle = color("--chart-bar");
    for (const node of nodes) {
        const direction = node.side ? 1 : -1;
        ctx.lineWidth = 1 + 5 * node.count / maximum;
        ctx.beginPath();
        ctx.moveTo(centerX + direction * boxWidth / 2, centerY);
        ctx.lineTo(node.x - direction * boxWidth / 2, node.y);
        ctx.stroke();
    }

    function card(x, y, title, detail, isAnchor = false) {
        ctx.lineWidth = 1;
        ctx.fillStyle = color(isAnchor ? "--gold" : "--surface-raised");
        ctx.strokeStyle = color(isAnchor ? "--gold" : "--control-line");
        ctx.beginPath();
        ctx.roundRect(x - boxWidth / 2, y - boxHeight / 2, boxWidth, boxHeight, 8);
        ctx.fill();
        ctx.stroke();
        ctx.fillStyle = color(isAnchor ? "--gold-ink" : "--ink");
        ctx.font = "600 15px Segoe UI, sans-serif";
        ctx.fillText(title, x, y - 8, boxWidth - 12);
        ctx.fillStyle = color(isAnchor ? "--gold-ink" : "--muted");
        ctx.font = "13px Segoe UI, sans-serif";
        ctx.fillText(detail, x, y + 12, boxWidth - 12);
    }

    card(centerX, centerY, networkData.anchor, "Starting product", true);
    for (const node of nodes) {
        card(node.x, node.y, "#" + node.rank + " " + node.name, format(node.count) + " shared");
    }
}

function updateNetwork(anchor, recommendations) {
    const canvas = $("network-canvas");
    const neighbours = recommendations.slice(0, 6);
    networkData = {anchor, neighbours};
    canvas.hidden = !neighbours.length;
    $("network-note").textContent = neighbours.length
        ? "Top " + neighbours.length + " direct neighbours. Thicker lines indicate more shared baskets."
        : anchor ? "No direct neighbours meet the current filters and threshold."
                 : "Choose a starting product to see its direct neighbours.";
    if (!neighbours.length) {
        canvas.removeAttribute("aria-label");
        return;
    }
    canvas.setAttribute("aria-label", "Co-occurrence network for " + anchor + ". " +
        neighbours.map((row, index) => (index + 1) + ". " + row.item + ", " +
            format(row.count) + " shared baskets").join("; "));
    drawNetwork();
}

async function graph(version) {
    const data = await request(url("/api/graph", Object.fromEntries(new FormData($("graph-form")))));
    if (version !== viewVersion) return;
    $("graph-summary").textContent = format(data.vertices) + " products · " + format(data.edges) +
        " connections · " + format(data.basket_count) + " baskets";
    $("anchor-summary").textContent = data.anchor ?
        data.anchor + " appears in " + format(data.anchor_baskets) + " selected baskets." : "Choose a starting product.";
    const anchorInEveryBasket = data.anchor_baskets > 0 && data.anchor_baskets === data.basket_count;
    $("anchor-note").hidden = !anchorInEveryBasket;
    $("anchor-note").textContent = anchorInEveryBasket ?
        "This product is present in every selected basket, so lift equals 1 for its neighbours. Widen the filters to compare association strength." : "";
    table("pairs", ["Product A", "Product B", "Shared baskets"], data.pairs.map(([a, b, n]) => [a, b, format(n)]));
    table("recommendations", ["Product", "Shared", "Support", "Confidence", "Lift"],
        data.recommendations.map(r => [r.item, format(r.count), (100 * r.support).toFixed(2) + "%",
            (100 * r.confidence).toFixed(2) + "%", r.lift.toFixed(3)]),
        "No related products meet this selection and threshold.");
    updateNetwork(data.anchor, data.recommendations);
    const levels = new Map();
    data.walk.forEach(([name, depth]) => {
        if (!levels.has(depth)) levels.set(depth, []);
        levels.get(depth).push(name);
    });
    $("walk").replaceChildren(...([...levels].map(([depth, items]) =>
        element("div", "Depth " + depth + " · " + items.join(", "), "depth"))));
    if (!levels.size) $("walk").append(element("p", "Select a product found in the current basket selection."));
}

async function sql(version) {
    const query = $("sql-form").elements.query.value;
    const download = $("sql-download");
    download.hidden = true;
    const data = await request(url("/api/sql", {query}));
    if (version !== viewVersion) return;
    const memberReport = query === "member_activity";
    const rows = memberReport ? data.rows.slice(0, 25) : data.rows;
    $("sql-preview").hidden = rows.length === data.rows.length;
    $("sql-preview").textContent = `Showing ${format(rows.length)} of ${format(data.rows.length)} matching members.`;
    download.href = url("/api/sql-export", {query});
    download.textContent = memberReport ? "Export all matching members" : "Export report CSV";
    download.hidden = false;
    const columns = rows.length ? Object.keys(rows[0]) : [];
    table("sql-table", columns.map(x => x.replaceAll("_", " ")), rows.map(row => columns.map(k => row[k])));
}

async function dataset(version) {
    const log = await request("/api/activity");
    if (version !== viewVersion) return;
    const audit = state.import_audit;
    const titles = {
        rows: "Record rows", rejected_rows: "Rejected rows", missing_values: "Missing values",
        invalid_dates: "Invalid dates", baskets: "Baskets", basket_lines: "Basket-product lines",
        members: "Members", items: "Products", start: "First date", end: "Last date",
        duplicate_groups: "Repeated combinations", extra_rows: "Additional rows in repeated combinations",
        normalised_rows: "Rows with changed names",
    };
    table("audit", ["Measure", "Value"], audit ? Object.entries(titles).map(([k, label]) =>
        [label, typeof audit[k] === "number" ? format(audit[k]) : audit[k]]) : [], "Import a dataset to view its audit.");
    table("normalisations", ["Original", "Canonical", "Rows"],
        audit ? audit.normalisations.map(r => [JSON.stringify(r.original), r.canonical, format(r.rows)]) : [],
        "No name changes recorded.");
    table("activity", ["Time (UTC)", "Action", "Detail"], log.map(r => [r.timestamp_utc, r.action, r.detail]));
}

async function refreshView() {
    const version = ++viewVersion;
    document.querySelectorAll(".export").forEach(link => link.href = url("/api/export"));
    document.querySelectorAll(".member-export").forEach(link => link.href = url("/api/member-export"));
    const labels = {member: "Member", item: "Contains", start: "From", end: "Through", size: "Distinct items"};
    $("scope").textContent = filters.size ? Array.from(filters).map(([key, value]) =>
        labels[key] + ": " + value).join(" · ") : "All baskets";
    const views = {overview, baskets, relationships: graph, sql, data: dataset};
    try {
        await views[panel](version);
    } catch (error) {
        if (version === viewVersion) notice(error.message, true);
    }
}

function editRow(name = "", count = 1) {
    const row = element("div", undefined, "edit-row");
    const item = element("input");
    item.setAttribute("list", "products");
    item.setAttribute("aria-label", "Product name");
    item.required = true;
    item.maxLength = 120;
    item.value = name;
    const units = element("input");
    units.type = "number";
    units.setAttribute("aria-label", "Record rows");
    units.required = true;
    units.min = 1;
    units.max = 1000000;
    units.value = count;
    const remove = element("button", "×");
    remove.type = "button";
    remove.setAttribute("aria-label", "Remove product");
    remove.onclick = () => row.remove();
    row.append(item, units, remove);
    $("edit-rows").append(row);
}

function editBasket(record, revision) {
    editing = {id: record?.id, revision};
    $("editor-title").textContent = record ? "Edit basket" : "New basket";
    $("editor-form").elements.member.value = record?.member || "";
    $("editor-form").elements.date.value = record?.date || "";
    $("edit-rows").replaceChildren();
    (record?.items || [["", 1]]).forEach(args => editRow(...args));
    $("editor-error").textContent = "";
    $("editor").showModal();
}

async function deleteBasket(record, revision) {
    if (!confirm("Delete the basket for member " + record.member + " on " + record.date + "?")) return;
    try {
        await mutation("/api/baskets/" + record.id, "DELETE", {revision});
        await loadState();
        await refreshView();
        notice("Basket deleted.");
    } catch (error) {
        notice(error.message, true);
    }
}

document.querySelectorAll("[data-panel]").forEach(button => {
    button.onclick = async () => {
        document.querySelectorAll("[data-panel]").forEach(node => node.removeAttribute("aria-current"));
        button.setAttribute("aria-current", "page");
        $(panel).hidden = true;
        panel = button.dataset.panel;
        $(panel).hidden = false;
        notice("");
        await refreshView();
    };
});
filterForm.onsubmit = event => {
    event.preventDefault();
    const values = Array.from(new FormData(filterForm)).map(([key, value]) => [key, value.trim()])
        .filter(([, value]) => value);
    const search = new URLSearchParams(values);
    if (["start", "end"].some(name => search.has(name) && !validDate(search.get(name)))) {
        notice("Enter valid From and Through dates in YYYY-MM-DD format.", true);
        return;
    }
    if (search.has("start") && search.has("end") && search.get("start") > search.get("end")) {
        notice("Start date must be on or before end date.", true);
        return;
    }
    filters = search;
    currentPage = 1;
    notice("");
    refreshView();
};
filterForm.onreset = () => {
    filters = new URLSearchParams();
    currentPage = 1;
    notice("");
    refreshView();
};
$("graph-form").onsubmit = $("sql-form").onsubmit = event => {
    event.preventDefault();
    notice("");
    refreshView();
};
$("prev").onclick = () => { currentPage--; refreshView(); };
$("next").onclick = () => { currentPage++; refreshView(); };
$("new-basket").onclick = () => editBasket(null, basketPage?.revision ?? state.revision);
$("add-row").onclick = () => editRow();
$("close-editor").onclick = () => $("editor").close();
$("editor-form").onsubmit = async event => {
    event.preventDefault();
    const fields = Object.fromEntries(new FormData(event.currentTarget));
    fields.date = fields.date.trim();
    if (!validDate(fields.date)) {
        $("editor-error").textContent = "Enter a valid basket date in YYYY-MM-DD format.";
        event.currentTarget.elements.date.focus();
        return;
    }
    const items = Array.from(document.querySelectorAll(".edit-row")).map(row =>
        Array.from(row.querySelectorAll("input")).map(input => input.value));
    const save = event.currentTarget.querySelector("[type=submit]");
    save.disabled = true;
    try {
        await mutation("/api/baskets" + (editing.id ? "/" + editing.id : ""), editing.id ? "PUT" : "POST",
            {...fields, items, revision: editing.revision});
        $("editor").close();
        await loadState();
        await refreshView();
        notice("Basket saved.");
    } catch (error) {
        $("editor-error").textContent = error.message;
    } finally {
        save.disabled = false;
    }
};
$("choose-file").onclick = () => $("file").click();
$("file").onchange = event => {
    $("file-name").textContent = event.currentTarget.files[0]?.name || "No file chosen";
};
$("upload").onclick = async () => {
    const file = $("file").files[0];
    if (!file) return notice("Choose a CSV file first.", true);
    const replace = state.revision > 0;
    if (replace && !confirm("Replace the working dataset with the selected CSV?")) return;
    try {
        const result = await request("/api/upload", {method: "POST", body: file, headers: {
            "X-Basket-Request": "1", "X-File-Name": encodeURIComponent(file.name),
            "X-Replace": replace ? "1" : "0", "X-Revision": String(state.revision),
        }});
        await loadState();
        await refreshView();
        notice("Imported " + format(result.import_audit.rows) + " record rows.");
    } catch (error) {
        notice(error.message, true);
    }
};
$("restore").onclick = async () => {
    if (state.revision > 0 && !confirm("Restore the bundled data and discard basket edits?")) return;
    try {
        await mutation("/api/restore", "POST", {replace: state.revision > 0, revision: state.revision});
        await loadState();
        await refreshView();
        notice("Bundled dataset loaded.");
    } catch (error) {
        notice(error.message, true);
    }
};
window.addEventListener("resize", () => {
    if (panel === "overview") drawList.forEach(args => draw(...args));
    if (panel === "relationships") drawNetwork();
});
setupCalendar();
loadState().then(refreshView).catch(error => notice(error.message, true));
