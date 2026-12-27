import json

import pandas as pd
import pytest

from evals.scorer import Scorer, columns_per_gold


@pytest.fixture
def make_scorer(tmp_path):
    def make(gold_tables, **rule):
        (tmp_path / "exec_result").mkdir()
        for letter, table in zip("abc", gold_tables, strict=False):
            pd.DataFrame(table).to_csv(
                tmp_path / "exec_result" / f"bq001_{letter}.csv", index=False
            )
        rule["instance_id"] = "bq001"
        (tmp_path / "spider2lite_eval.jsonl").write_text(json.dumps(rule))
        return Scorer(tmp_path)

    return make


GOLD = {"city": ["Austin", "Boston"], "trips": [10.0, 20.0]}


def test_extra_columns_new_names_and_small_differences_are_fine(make_scorer):
    scorer = make_scorer([GOLD])
    predicted = pd.DataFrame({"n": [10.004, 20.0], "extra": [1, 2], "name": ["Austin", "Boston"]})
    assert scorer.is_correct("bq001", predicted)


def test_wrong_value_missing_column_and_empty_result_fail(make_scorer):
    scorer = make_scorer([GOLD])
    assert not scorer.is_correct("bq001", pd.DataFrame({**GOLD, "trips": [10.0, 21.0]}))
    assert not scorer.is_correct("bq001", pd.DataFrame({"trips": [10.0, 20.0]}))
    assert not scorer.is_correct("bq001", pd.DataFrame({"city": [], "trips": []}))


@pytest.mark.parametrize("ignore_order", [True, False])
def test_row_order_follows_the_rule(make_scorer, ignore_order):
    scorer = make_scorer([GOLD], ignore_order=ignore_order)
    reversed_rows = pd.DataFrame(GOLD).iloc[::-1]
    assert scorer.is_correct("bq001", reversed_rows) == ignore_order


def test_any_accepted_answer_is_enough(make_scorer):
    scorer = make_scorer([GOLD, {"trips": [30]}])
    assert scorer.is_correct("bq001", pd.DataFrame({"x": [30]}))


def test_only_the_listed_columns_are_checked(make_scorer):
    scorer = make_scorer([GOLD], condition_cols=[1])
    assert scorer.is_correct("bq001", pd.DataFrame({"trips": [10.0, 20.0]}))


def test_columns_per_gold():
    assert columns_per_gold([], 2) == [[], []]
    assert columns_per_gold([1, 2], 2) == [[1, 2], [1, 2]]
    assert columns_per_gold([[1], [2]], 2) == [[1], [2]]
    assert columns_per_gold([1, 2], 1) == [[1]]  # same as the official script
