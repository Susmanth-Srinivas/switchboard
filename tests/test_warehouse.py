import concurrent.futures

import pytest
from google.api_core import exceptions

from switchboard import config
from switchboard.warehouse import QueryError, Warehouse, fold_shards
from tests.fakes import FakeBigQuery, FakeJob


def test_select_runs_after_a_dry_run_and_sets_the_byte_cap():
    client = FakeBigQuery()
    result = Warehouse(client).run_select("SELECT 1 AS n")
    dry_run, real_run = client.job_configs
    assert dry_run.dry_run
    assert not real_run.dry_run
    assert real_run.maximum_bytes_billed == config.MAX_BYTES_BILLED
    assert result.bytes_scanned == 100


@pytest.mark.parametrize("statement_type", ["DELETE", "CREATE_TABLE", "SCRIPT", "EXPORT_DATA"])
def test_anything_but_select_stops_at_the_dry_run(statement_type):
    client = FakeBigQuery(FakeJob(statement_type=statement_type))
    with pytest.raises(QueryError, match="Only one SELECT"):
        Warehouse(client).run_select("...")
    assert len(client.job_configs) == 1


def test_query_over_the_cap_stops_at_the_dry_run():
    client = FakeBigQuery(FakeJob(size=config.MAX_BYTES_BILLED + 1))
    with pytest.raises(QueryError, match="limit is 20 GiB"):
        Warehouse(client).run_select("SELECT * FROM big")
    assert len(client.job_configs) == 1


def test_bad_sql_becomes_an_error_the_agent_can_read():
    client = FakeBigQuery(error=exceptions.BadRequest("Unrecognized name: x"))
    with pytest.raises(QueryError, match="Unrecognized name"):
        Warehouse(client).run_select("SELECT x")


def test_quota_error_is_not_blamed_on_the_agent():
    error = exceptions.Forbidden("Quota exceeded", errors=[{"reason": "quotaExceeded"}])
    with pytest.raises(exceptions.Forbidden):
        Warehouse(FakeBigQuery(error=error)).run_select("SELECT 1")


def test_slow_query_is_cancelled():
    job = FakeJob(error=concurrent.futures.TimeoutError())
    with pytest.raises(QueryError, match="longer than"):
        Warehouse(FakeBigQuery(job)).run_select("SELECT 1")
    assert job.cancelled


def test_fold_shards():
    names = ["events_20210101", "events_20210102", "events_20210103", "users", "tax_2015"]
    assert fold_shards(names) == [
        "events_* (3 tables, suffix 20210101 to 20210103)",
        "tax_2015",
        "users",
    ]
