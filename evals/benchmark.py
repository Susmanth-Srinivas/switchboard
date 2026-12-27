"""Download Spider 2.0 Lite and load its BigQuery tasks.

Run once:  python -m evals.benchmark
"""

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

REPO_URL = "https://github.com/xlang-ai/Spider2"
# A fixed commit, so the questions and gold answers cannot change under us.
COMMIT = "cafb867313aab4e674652054198f383cf4018943"

DATA_DIR = Path("data")
REPO_DIR = DATA_DIR / "spider2"
LITE_DIR = REPO_DIR / "spider2-lite"
GOLD_DIR = LITE_DIR / "evaluation_suite" / "gold"
SCHEMA_PATH = "spider2-lite/resource/databases/bigquery"
SPLIT_FILE = DATA_DIR / "split.json"


@dataclass
class Task:
    id: str
    question: str
    database: str  # the benchmark's own name for a group of datasets
    datasets: list[str]
    notes: str


def git(*args):
    result = subprocess.run(
        ["git", "-C", str(REPO_DIR), *args], check=True, capture_output=True, text=True
    )
    return result.stdout


def download():
    REPO_DIR.mkdir(parents=True, exist_ok=True)
    git("init", "--quiet")
    git(
        "sparse-checkout", "set", "spider2-lite/evaluation_suite", "spider2-lite/resource/documents"
    )
    git("fetch", "--quiet", "--depth=1", "--filter=blob:none", REPO_URL, COMMIT)
    # Later file reads fetch from this remote, because the first fetch skips file contents.
    git("config", "remote.origin.url", REPO_URL)
    git("config", "remote.origin.promisor", "true")
    git("checkout", "--quiet", COMMIT)


def datasets_by_database():
    """The benchmark keeps one folder per database, with one folder per dataset inside."""
    datasets = {}
    for path in git("ls-tree", "-r", "-d", "--name-only", "HEAD", SCHEMA_PATH + "/").splitlines():
        parts = path.removeprefix(SCHEMA_PATH + "/").split("/")
        if len(parts) == 2:
            database, dataset = parts
            datasets.setdefault(database, []).append(dataset)
    return datasets


def load_tasks():
    """BigQuery tasks that have a reference query, keyed by id."""
    datasets = datasets_by_database()
    tasks = {}
    for line in (LITE_DIR / "spider2-lite.jsonl").read_text().splitlines():
        row = json.loads(line)
        task_id = row["instance_id"]
        if not task_id.startswith(("bq", "ga")) or not reference_path(task_id).exists():
            continue
        notes = ""
        if row["external_knowledge"]:
            notes = (LITE_DIR / "resource/documents" / row["external_knowledge"]).read_text()
        tasks[task_id] = Task(task_id, row["question"], row["db"], datasets[row["db"]], notes)
    return tasks


def reference_path(task_id):
    return GOLD_DIR / "sql" / f"{task_id}.sql"


if __name__ == "__main__":
    download()
    print(f"{len(load_tasks())} BigQuery tasks with a reference query")
