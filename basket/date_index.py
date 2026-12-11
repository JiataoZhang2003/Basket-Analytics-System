"""Balanced search tree for inclusive basket activity date ranges."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class _DateNode:
    day: str
    baskets: int
    left: "_DateNode | None"
    right: "_DateNode | None"


class BasketDateIndex:
    def __init__(self, daily_counts):
        """Build from chronologically sorted rows with exactly one row per day."""
        rows = tuple(daily_counts)

        def build(lo, hi):
            if lo == hi:
                return None
            mid = (lo + hi) // 2
            day, baskets = rows[mid]
            return _DateNode(day, baskets, build(lo, mid), build(mid + 1, hi))

        self._root = build(0, len(rows))

    def between(self, start="", end=""):
        """Return matching dates and basket counts in chronological order."""
        matches = []

        def visit(node):
            if node is None:
                return
            if not start or start < node.day:
                visit(node.left)
            if (not start or start <= node.day) and (not end or node.day <= end):
                matches.append((node.day, node.baskets))
            if not end or node.day < end:
                visit(node.right)

        visit(self._root)
        return matches
