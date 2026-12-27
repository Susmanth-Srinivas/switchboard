"""Safe, read only access to BigQuery.

Every query in the project goes through Warehouse.run_select, so the safety
rules live in one place:
  1. A dry run, which is free, checks the SQL and estimates the bytes.
  2. Only a single SELECT statement is allowed.
  3. Queries over the byte cap are refused.
  4. The real run also sets maximum_bytes_billed, so BigQuery enforces the cap.
"""

import concurrent.futures
import re
from dataclasses import dataclass

import pandas as pd
from google.api_core import exceptions
from google.cloud import bigquery

from switchboard import config

QUOTA_REASONS = {"quotaExceeded", "rateLimitExceeded"}


class QueryError(Exception):
    """The SQL is wrong or not allowed. The agent can read this and try again."""


@dataclass
class QueryResult:
    rows: pd.DataFrame
    total_rows: int
    bytes_scanned: int


class Warehouse:
    def __init__(self, client=None, max_bytes=config.MAX_BYTES_BILLED):
        self.client = client or bigquery.Client(location=config.BIGQUERY_LOCATION)
        self.max_bytes = max_bytes

    def dry_run(self, sql):
        """Check the SQL without running it. Returns the estimated bytes."""
        # The cache is off so that a repeated query still reports its real size.
        job_config = bigquery.QueryJobConfig(dry_run=True, use_query_cache=False)
        try:
            job = self.client.query(sql, job_config=job_config)
        except exceptions.ClientError as error:
            raise_if_quota(error)
            raise QueryError(error.message) from error

        if job.statement_type != "SELECT":
            raise QueryError(f"Only one SELECT statement is allowed, got {job.statement_type}.")
        if job.total_bytes_processed > self.max_bytes:
            raise QueryError(
                f"Query would scan {job.total_bytes_processed / config.GIB:.1f} GiB and the "
                f"limit is {self.max_bytes / config.GIB:.0f} GiB. Select fewer columns or "
                "filter on the partition or table suffix."
            )
        return job.total_bytes_processed

    def run_select(self, sql):
        bytes_scanned = self.dry_run(sql)
        job_config = bigquery.QueryJobConfig(maximum_bytes_billed=self.max_bytes)
        try:
            job = self.client.query(sql, job_config=job_config)
            rows = job.result(
                timeout=config.QUERY_TIMEOUT_SECONDS, max_results=config.MAX_RESULT_ROWS
            )
            return QueryResult(
                rows=rows.to_dataframe(create_bqstorage_client=False),
                total_rows=rows.total_rows,
                bytes_scanned=bytes_scanned,
            )
        except concurrent.futures.TimeoutError as error:
            job.cancel()
            raise QueryError(
                f"Query took longer than {config.QUERY_TIMEOUT_SECONDS} seconds."
            ) from error
        except exceptions.ClientError as error:
            raise_if_quota(error)
            raise QueryError(error.message) from error

    def list_tables(self, dataset):
        """Table names in a dataset, with date sharded tables folded into one line."""
        try:
            names = [table.table_id for table in self.client.list_tables(dataset)]
        except (exceptions.ClientError, ValueError) as error:
            raise_if_quota(error)
            raise QueryError(str(error)) from error
        return fold_shards(names)

    def get_schema(self, table):
        """Columns, size and three sample rows. None of this is billed."""
        try:
            info = self.client.get_table(table)
            columns = []
            for field in info.schema:
                columns.extend(flatten_field(field))
            samples = []
            if info.table_type == "TABLE":  # views have no stored rows to read
                for row in self.client.list_rows(info, max_results=3):
                    samples.append({key: str(value)[:200] for key, value in row.items()})
        except (exceptions.ClientError, ValueError) as error:
            raise_if_quota(error)
            raise QueryError(str(error)) from error
        return {
            "table": table,
            "rows": info.num_rows,
            "size_gib": round((info.num_bytes or 0) / config.GIB, 2),
            "partitioned_by": info.time_partitioning.field or "_PARTITIONTIME"
            if info.time_partitioning
            else None,
            "columns": columns,
            "sample_rows": samples,
        }


def raise_if_quota(error):
    """A quota error is our problem, not the agent's, so it must not count as bad SQL."""
    reasons = {detail.get("reason") for detail in getattr(error, "errors", None) or []}
    if isinstance(error, exceptions.TooManyRequests) or reasons & QUOTA_REASONS:
        raise error


def flatten_field(field, prefix=""):
    """Turn a nested field into lines such as 'geo.country STRING: description'."""
    name = prefix + field.name
    repeated = "REPEATED " if field.mode == "REPEATED" else ""
    description = f": {field.description}" if field.description else ""
    lines = [f"{name} {repeated}{field.field_type}{description}"]
    for child in field.fields:
        lines.extend(flatten_field(child, prefix=name + "."))
    return lines


def fold_shards(names):
    """Fold events_20210101, events_20210102, ... into one events_* entry."""
    shards = {}
    tables = []
    for name in sorted(names):
        match = re.fullmatch(r"(.*?)(\d{4,8})", name)
        if match:
            shards.setdefault(match.group(1), []).append(match.group(2))
        else:
            tables.append(name)
    for prefix, suffixes in shards.items():
        if len(suffixes) < 3:
            tables.extend(prefix + suffix for suffix in suffixes)
        else:
            tables.append(
                f"{prefix}* ({len(suffixes)} tables, suffix {suffixes[0]} to {suffixes[-1]})"
            )
    return sorted(tables)
