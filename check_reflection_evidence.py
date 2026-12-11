"""Reproduce the report's counterexamples and threshold sensitivity checks."""

import json
import math
import random
import shutil
import tempfile
from functools import lru_cache
from pathlib import Path

from basket.domain import BasketFilter, CsvLoader, ItemGraph
from basket.repository import BasketRepository


def counterexamples(project):
    filters = BasketFilter(item='whole milk', start='2015-12-01', end='2015-12-30', size=2)
    with tempfile.TemporaryDirectory() as temporary:
        db = Path(temporary) / 'baskets.sqlite3'
        shutil.copyfile(project / 'data/baskets.sqlite3', db)
        repo = BasketRepository(db)
        with repo.connect() as conn:
            selected = repo.query(conn, filters, 'overview')['rows'][0]
            premature_filter = conn.execute('''
                SELECT COUNT(*) FROM (
                    SELECT t.transaction_id FROM transactions t
                    JOIN basket_items bi ON bi.transaction_id = t.transaction_id
                    JOIN items i ON i.item_id = bi.item_id
                    WHERE t.day BETWEEN ? AND ? AND i.name = ?
                    GROUP BY t.transaction_id HAVING COUNT(*) = 2
                )
            ''', (filters.start, filters.end, filters.item)).fetchone()[0]
            full = ItemGraph(repo.grouped_items(conn, BasketFilter()))
            conditioned = ItemGraph(repo.grouped_items(conn, BasketFilter(item=filters.item)))

    overall = next(row for row in full.recommend(filters.item, 1, 200, 'lift')
                   if row['item'] == 'other vegetables')
    within = conditioned.recommend(filters.item, 1, 200, 'lift')
    within_pair = next(row for row in within if row['item'] == overall['item'])
    neutral = sum(math.isclose(row['lift'], 1.0, rel_tol=0, abs_tol=1e-12) for row in within)
    assert (premature_filter, selected['baskets'], selected['basket_lines']) == (0, 46, 92)
    assert within_pair['count'] == overall['count'] == 222 and neutral == len(within)
    return {
        'basket_grain': {'group_after_filtering_item_rows': premature_filter,
                         'selected_baskets': selected['baskets'], 'detail_lines': selected['basket_lines']},
        'lift': {'full_scope_baskets': full.basket_count, 'conditioned_baskets': conditioned.basket_count,
                 'whole_milk_other_vegetables_count': overall['count'], 'full_scope_lift': overall['lift'],
                 'conditioned_lift': within_pair['lift'], 'conditioned_neighbours': len(within),
                 'conditioned_neighbours_at_one': neutral},
    }


def evaluate_thresholds(batch, cutoff):
    training = [products for (_, day), products in batch.baskets.items() if day < cutoff]
    holdout = [sorted(products) for (_, day), products in sorted(batch.baskets.items())
               if day >= cutoff and len(products) >= 2]
    graph = ItemGraph(training)
    popular = sorted(graph.frequency, key=lambda item: (-graph.frequency[item], item))
    rng = random.Random(42)
    cases = [rng.sample(basket, 2) for basket in holdout]

    @lru_cache(maxsize=None)
    def rank(anchor, minimum, method):
        if method == 'popularity':
            return tuple(item for item in popular if item != anchor)[:5]
        return tuple(row['item'] for row in graph.recommend(anchor, minimum, 5, method))

    def score(method, minimum):
        lists = [(rank(anchor, minimum, method), target) for anchor, target in cases]
        hits = sum(target in predictions for predictions, target in lists)
        covered = sum(bool(predictions) for predictions, _ in lists)
        return {'hits': hits, 'covered': covered, 'hit_at_5': hits / len(cases),
                'coverage': covered / len(cases)}

    return {'cutoff': cutoff, 'train_baskets': len(training), 'test_baskets': len(cases),
            'popularity': score('popularity', 1),
            'graph': {str(minimum): {method: score(method, minimum) for method in ('count', 'lift')}
                      for minimum in (1, 5, 10, 20)}}


if __name__ == '__main__':
    project = Path.cwd()
    batch = CsvLoader().read((project / 'data/Supermarket_dataset_PAI.csv').read_bytes())
    results = {**counterexamples(project), 'seed': 42, 'k': 5,
               'sensitivity': [evaluate_thresholds(batch, cutoff) for cutoff in ('2015-07-01', '2015-10-01')]}
    print(json.dumps(results, indent=2, ensure_ascii=False))
