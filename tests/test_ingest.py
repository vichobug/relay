import json
from pathlib import Path

import pytest

from relay.ingest import ingest, parse_dag, parse_sql, redact

CORPORA = Path(__file__).parent.parent / "corpora"
AIRLINE = CORPORA / "airline"
SECRETS = {"streaming": ["TempoPass2025", "sk-live-4b3c", "xoxb-1234567890"],
           "airline": ["BluefinSky42", "sk-live-7e6d"]}


@pytest.fixture(scope="module", params=sorted(SECRETS))
def corpus(request):
    return request.param, ingest(CORPORA / request.param)


def test_sql_lineage_resolves_dbt_refs_and_ignores_ctes():
    sql = "WITH d AS (SELECT * FROM {{ ref('stg_a') }}) SELECT * FROM d JOIN {{ source('w', 'snow') }} s ON 1=1"
    assert parse_sql(sql) == ["stg_a", "w.snow"]


def test_dag_tasks_schedule_and_fan_out():
    dag = parse_dag((AIRLINE / "repo/dags/weekly_report.py").read_text())
    assert dag["schedule"] == "0 7 * * 1"
    assert ("stg_bookings", "fct_route_revenue") in dag["edges"]
    assert ("rpt_weekly_bookings", "email_report") in dag["edges"]
    assert dag["tasks"]["fct_loyalty_segments"]["builds"] == ["fct_loyalty_segments"]


def test_secrets_redacted_without_shifting_lines():  # R-PRIV-01
    raw = 'URL = "postgresql://u:pw123@h:5432/db"\nKEY = "sk-live-abcdef123456"\npassword: hunter2\n'
    clean, n = redact(raw)
    assert "pw123" not in clean and "sk-live" not in clean and "hunter2" not in clean
    assert clean.count("\n") == raw.count("\n") and n >= 3


def test_no_secret_reaches_stored_chunks(corpus):  # R-PRIV-01
    name, result = corpus
    blob = json.dumps([c.text for c in result.chunks])
    for secret in SECRETS[name]:
        assert secret not in blob


def test_direct_messages_skipped_with_reason(corpus):  # R-PRIV-04
    _, result = corpus
    dms = [s for s in result.skipped if "/dm-" in s["path"]]
    assert dms and all("R-PRIV-04" in s["reason"] for s in dms)
    assert not any("lunch" in c.text for c in result.chunks)


def test_binary_files_skipped_not_dropped():
    assert any(s["path"].endswith("logo.png") for s in ingest(AIRLINE).skipped)


def test_graph_connects_ticket_to_model():
    assert ingest(AIRLINE).graph.has_edge("ticket:COM-210", "table:fct_loyalty_segments")


def test_citation_ids_are_unique(corpus):
    _, result = corpus
    ids = [c.id for c in result.chunks]
    assert len(ids) == len(set(ids))
