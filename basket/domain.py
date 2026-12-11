"""CSV validation and weighted item co-occurrence, independent of storage."""

import csv
import hashlib
import io
import re
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from datetime import date, datetime
from heapq import nsmallest
from itertools import combinations


class ValidationError(ValueError):
    """Input cannot be accepted as supplied."""


class ConflictError(ValidationError):
    """The requested change conflicts with saved data."""


def member_key(value):
    value = value.strip() if isinstance(value, str) else ""
    if not re.fullmatch(r"[0-9]{1,24}", value):
        raise ValidationError("Member number must contain 1–24 digits.")
    return value


def item_key(value):
    value = " ".join(value.split()).casefold() if isinstance(value, str) else ""
    if not value or len(value) > 120 or any(ord(c) < 32 for c in value):
        raise ValidationError("Enter a product name of 1–120 characters.")
    return value


def iso_date(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValidationError("Enter a date in YYYY-MM-DD format.")
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise ValidationError("Enter a valid calendar date.") from exc


def integer(value, low, high, label):
    if type(value) is int and low <= value <= high:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,9}", value):
        number = int(value)
        if low <= number <= high:
            return number
    raise ValidationError(f"{label} must be a whole number from {low} to {high}.")


@dataclass(frozen=True)
class BasketFilter:
    member: str = ""
    item: str = ""
    start: str = ""
    end: str = ""
    size: int | None = None

    @classmethod
    def parse(cls, values):
        start = iso_date(values["start"]) if values.get("start") else ""
        end = iso_date(values["end"]) if values.get("end") else ""
        if start and end and start > end:
            raise ValidationError("Start date must be on or before end date.")
        return cls(
            member_key(values["member"]) if values.get("member") else "",
            item_key(values["item"]) if values.get("item") else "",
            start,
            end,
            integer(values["size"], 1, 5000, "Basket size") if values.get("size") else None,
        )


@dataclass(frozen=True)
class ImportBatch:
    digest: str
    baskets: dict
    audit: dict


class CsvLoader:
    columns = {"Member_number", "Date", "itemDescription"}

    def read(self, content):
        try:
            return self._read(content)
        except (UnicodeDecodeError, csv.Error) as exc:
            raise ValidationError("The file must be a well-formed UTF-8 CSV.") from exc

    def _read(self, content):
        reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig"), newline=""), strict=True)
        if len(reader.fieldnames or []) != 3 or set(reader.fieldnames) != self.columns:
            raise ValidationError("CSV headers must be Member_number, Date and itemDescription.")
        baskets = defaultdict(Counter)
        changed_names = Counter()
        problems = Counter()
        examples = []
        raw_rows = 0
        for row in reader:
            raw_rows += 1
            error = ""
            if None in row or any(value is None for value in row.values()):
                error = "wrong number of fields"
            elif any(not value.strip() for value in row.values()):
                error = "missing value"
            else:
                try:
                    member = member_key(row["Member_number"])
                    raw_date = row["Date"].strip()
                    if not re.fullmatch(r"[0-9]{2}-[0-9]{2}-[0-9]{4}", raw_date):
                        raise ValueError("expected DD-MM-YYYY")
                    day = datetime.strptime(raw_date, "%d-%m-%Y").date().isoformat()
                    product = item_key(row["itemDescription"])
                except ValidationError as exc:
                    error = str(exc)
                except ValueError:
                    error = "invalid DD-MM-YYYY date"
            if error:
                problems[error] += 1
                if len(examples) < 6:
                    examples.append(f"line {reader.line_num}: {error}")
                continue
            baskets[member, day][product] += 1
            if product != row["itemDescription"]:
                changed_names[row["itemDescription"], product] += 1
        if problems:
            totals = ", ".join(f"{k}: {v}" for k, v in sorted(problems.items()))
            raise ValidationError(f"Import rejected ({totals}). " + "; ".join(examples))
        if not baskets:
            raise ValidationError("CSV contains no data records.")
        frequencies = [n for entries in baskets.values() for n in entries.values()]
        audit = {
            "rows": raw_rows, "rejected_rows": 0, "missing_values": 0, "invalid_dates": 0,
            "baskets": len(baskets), "basket_lines": len(frequencies),
            "members": len({m for m, _ in baskets}),
            "items": len({item for values in baskets.values() for item in values}),
            "start": min(day for _, day in baskets), "end": max(day for _, day in baskets),
            "duplicate_groups": sum(n > 1 for n in frequencies),
            "extra_rows": sum(n - 1 for n in frequencies),
            "normalised_rows": sum(changed_names.values()),
            "normalisations": [
                {"original": original, "canonical": canonical, "rows": count}
                for (original, canonical), count in sorted(changed_names.items())
            ],
        }
        return ImportBatch(hashlib.sha256(content).hexdigest(), dict(baskets), audit)


class ItemGraph:
    """An undirected adjacency map. Each basket contributes at most one count per edge."""

    def __init__(self, baskets):
        self.neighbors = defaultdict(Counter)
        self.frequency = Counter()
        self.basket_count = 0
        for basket in baskets:
            products = set(basket)
            if not products:
                continue
            self.basket_count += 1
            for item in products:
                self.frequency[item] += 1
                self.neighbors[item]
            for a, b in combinations(products, 2):
                self.neighbors[a][b] += 1
                self.neighbors[b][a] += 1

    def pairs(self, limit):
        edges = (
            (a, b, count)
            for a, neighbors in self.neighbors.items()
            for b, count in neighbors.items()
            if a < b
        )
        return nsmallest(limit, edges, key=lambda row: (-row[2], row[0], row[1]))

    def recommend(self, item, minimum, limit, rank):
        if rank not in {"count", "confidence", "lift"}:
            raise ValidationError("Choose count, confidence or lift.")
        return nsmallest(limit, self._scores(item, minimum),
                         key=lambda row: (-row[rank], -row["count"], row["item"]))

    def _scores(self, item, minimum):
        for other, count in self.neighbors.get(item, {}).items():
            if count < minimum:
                continue
            confidence = count / self.frequency[item]
            yield {
                "item": other, "count": count, "support": count / self.basket_count,
                "confidence": confidence,
                "lift": confidence * self.basket_count / self.frequency[other],
            }

    def bfs(self, item, max_depth, minimum=1):
        if item not in self.neighbors:
            return []
        pending = deque([(item, 0)])
        seen = {item}
        results = []
        while pending:
            node, depth = pending.popleft()
            results.append((node, depth))
            if depth == max_depth:
                continue
            for neighbor in sorted(self.neighbors[node]):
                if neighbor not in seen and self.neighbors[node][neighbor] >= minimum:
                    seen.add(neighbor)
                    pending.append((neighbor, depth + 1))
        return results
