"""Score a query result against the gold answers, using the official Spider 2.0 rules.

The rules are ported from spider2-lite/evaluation_suite/evaluate.py:
  - Compare result tables, not SQL text.
  - Every gold column must match some predicted column. Extra columns are fine,
    and column names are ignored.
  - Numbers may differ by 0.01. Empty cells count as 0.
  - Some tasks ignore row order, and some only check certain columns.
  - Some tasks have several accepted answers. Matching any one is enough.
"""

import io
import json
import math
import re

import pandas as pd

from evals.benchmark import GOLD_DIR

TOLERANCE = 1e-2


class Scorer:
    def __init__(self, gold_dir=GOLD_DIR):
        self.gold_dir = gold_dir
        self.rules = {}
        for line in (gold_dir / "spider2lite_eval.jsonl").read_text().splitlines():
            rule = json.loads(line)
            self.rules[rule["instance_id"]] = rule

    def gold_tables(self, task_id):
        results_dir = self.gold_dir / "exec_result"
        single = results_dir / f"{task_id}.csv"
        if single.exists():
            return [pd.read_csv(single)]
        pattern = re.compile(rf"{re.escape(task_id)}_[a-z]\.csv")
        paths = sorted(p for p in results_dir.glob(f"{task_id}_*.csv") if pattern.fullmatch(p.name))
        if not paths:
            raise FileNotFoundError(f"No gold result for {task_id}")
        return [pd.read_csv(path) for path in paths]

    def is_correct(self, task_id, predicted):
        if predicted.empty:
            return False
        # Save and reload as CSV, because the gold tables went through CSV too.
        predicted = pd.read_csv(io.StringIO(predicted.to_csv(index=False)))
        rule = self.rules[task_id]
        gold_tables = self.gold_tables(task_id)
        columns = columns_per_gold(rule.get("condition_cols"), len(gold_tables))
        ignore_order = rule.get("ignore_order", False)
        try:
            return any(
                tables_match(predicted, gold, cols, ignore_order)
                for gold, cols in zip(gold_tables, columns, strict=False)
            )
        except IndexError:
            # A few rules name a column that one gold table lacks. The official
            # script scores the answer as wrong when it gets that far.
            return False


def columns_per_gold(columns, gold_count):
    """The rules file gives one column list for all gold tables, or one list for each."""
    if columns in (None, [], [[]], [None]):
        return [[]] * gold_count
    if gold_count == 1:
        # The official script only uses the first entry here, even when the list has more.
        # We keep that behaviour so that our scores can be compared with published ones.
        first = columns[0]
        return [first if isinstance(first, list) else [first] if first else []]
    if all(isinstance(item, list) for item in columns):
        return columns
    return [columns] * gold_count


def tables_match(predicted, gold, gold_columns, ignore_order):
    if gold_columns:
        gold = gold.iloc[:, gold_columns]
    predicted_vectors = predicted.transpose().values.tolist()
    return all(
        any(vectors_match(gold_vector, vector, ignore_order) for vector in predicted_vectors)
        for gold_vector in gold.transpose().values.tolist()
    )


def vectors_match(left, right, ignore_order):
    if len(left) != len(right):
        return False
    left = [0 if pd.isna(value) else value for value in left]
    right = [0 if pd.isna(value) else value for value in right]
    if ignore_order:
        left = sorted(left, key=sort_key)
        right = sorted(right, key=sort_key)
    return all(values_match(a, b) for a, b in zip(left, right, strict=True))


def sort_key(value):
    return (str(value), isinstance(value, (int, float)))


def values_match(a, b):
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(a, b, abs_tol=TOLERANCE)
    return a == b
