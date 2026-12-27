"""Pick the dev and test questions. Run once, commit data/split.json, never rerun.

Databases that share a dataset are put in one group, and a whole group goes to
either dev or test. That way nothing learned about a schema on dev can help on test.
"""

import json
import random

from evals.benchmark import SPLIT_FILE, load_tasks
from evals.check_references import CHECK_FILE

SEED = 7
DEV_SHARE = 0.4


def group_tasks(tasks):
    """Group task ids so that no two groups share a dataset."""
    groups = []  # pairs of (datasets, task ids)
    for task in tasks:
        datasets = set(task.datasets)
        task_ids = [task.id]
        separate = []
        for group_datasets, group_ids in groups:
            if group_datasets & datasets:
                datasets |= group_datasets
                task_ids = group_ids + task_ids
            else:
                separate.append((group_datasets, group_ids))
        groups = separate + [(datasets, task_ids)]
    return [sorted(task_ids) for _, task_ids in groups]


def make_split(tasks, dev_share=DEV_SHARE, seed=SEED):
    """Use every task, with about dev_share of them in dev."""
    groups = sorted(group_tasks(tasks))
    random.Random(seed).shuffle(groups)

    # Give each group to the split that is further from full.
    dev, test = [], []
    for group in groups:
        if len(dev) / dev_share <= len(test) / (1 - dev_share):
            dev.extend(group)
        else:
            test.extend(group)
    return {"dev": sorted(dev), "test": sorted(test)}


def main():
    if SPLIT_FILE.exists():
        raise SystemExit(f"{SPLIT_FILE} exists. Changing it would make old results useless.")
    checks = json.loads(CHECK_FILE.read_text())
    usable = [task for task in load_tasks().values() if checks[task.id]["status"] == "match"]
    split = make_split(usable)
    SPLIT_FILE.write_text(json.dumps(split, indent=2) + "\n")
    print(f"{len(usable)} usable, {len(split['dev'])} dev, {len(split['test'])} test")


if __name__ == "__main__":
    main()
