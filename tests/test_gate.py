import json

from evals import gate
from evals.benchmark import SPLIT_FILE

RIGHT = {"correct": True}
WRONG = {"correct": False}


def test_gate_allows_one_miss():
    assert gate.passes([RIGHT] * 4 + [WRONG])
    assert not gate.passes([RIGHT] * 3 + [WRONG] * 2)


def test_outages_count_as_misses():
    assert not gate.passes([RIGHT] * 3)


def test_gate_never_uses_the_test_split():
    assert set(gate.QUESTIONS) <= set(json.loads(SPLIT_FILE.read_text())["dev"])
