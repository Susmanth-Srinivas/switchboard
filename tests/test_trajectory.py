from evals.trajectory import answer_was_tested, looked_before_querying, verifier_report


def call(name, ok=True, sql=""):
    return {"name": name, "ok": ok, "args": {"sql": sql}}


def record(correct, attempts=(), retries=0):
    attempts = [{"correct": right, "passed": passed} for right, passed in attempts]
    return {"correct": correct, "attempts": attempts, "verifier_retries": retries}


def test_schema_has_to_come_before_the_first_query():
    schema, query = call("get_schema"), call("run_sql")
    assert looked_before_querying([call("list_tables"), schema, query])
    assert not looked_before_querying([query, schema])
    assert not looked_before_querying([call("get_schema", ok=False), query])
    assert not looked_before_querying([schema])


def test_the_final_query_has_to_be_one_that_ran():
    calls = [call("run_sql", sql="SELECT 1\n"), call("run_sql", ok=False, sql="SELECT 2")]
    assert answer_was_tested({"sql": "SELECT 1", "trajectory": calls})
    assert not answer_was_tested({"sql": "SELECT 2", "trajectory": calls})
    assert not answer_was_tested({"sql": None, "trajectory": calls})


def test_verifier_report_counts_verdicts_and_retries():
    report = verifier_report(
        [
            record(True, [(True, True)]),
            record(False, [(False, True)]),
            record(True, [(False, False), (True, True)], retries=1),
            record(False, [(True, False), (False, True)], retries=1),
        ]
    )
    assert report["right_query_passed"] == 2
    assert report["wrong_query_passed"] == 2
    assert report["right_query_sent_back"] == 1
    assert report["wrong_query_sent_back"] == 1
    assert (report["retry_fixed_it"], report["retry_broke_it"]) == (1, 1)
    assert (report["first_queries_correct"], report["final_queries_correct"]) == (2, 2)
