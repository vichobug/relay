import json
from pathlib import Path

import pytest

from relay.ingest import ingest, parse_dag, parse_sql, redact

CORPUS = Path(__file__).parent.parent / "corpus"


@pytest.fixture(scope="module")
def result():
    return ingest(CORPUS)


def test_sql_lineage_resolves_dbt_refs_and_ignores_ctes():
    sql = "WITH d AS (SELECT * FROM {{ ref('stg_a') }}) SELECT * FROM d JOIN {{ source('w', 'snow') }} s ON 1=1"
    assert parse_sql(sql) == ["stg_a", "w.snow"]


def test_dag_tasks_schedule_and_fan_out():
    dag = parse_dag((CORPUS / "repo/dags/daily_load.py").read_text())
    assert dag["schedule"] == "0 6 * * *"
    assert ("stg_meter_reads", "fct_capacity") in dag["edges"]
    assert ("stg_meter_reads", "fct_snow_loss") in dag["edges"]
    assert dag["tasks"]["fct_capacity"]["builds"] == ["fct_capacity"]


def test_secrets_redacted_without_shifting_lines():  # R-PRIV-01
    raw = 'URL = "postgresql://u:pw123@h:5432/db"\nKEY = "sk-live-abcdef123456"\npassword: hunter2\n'
    clean, n = redact(raw)
    assert "pw123" not in clean and "sk-live" not in clean and "hunter2" not in clean
    assert clean.count("\n") == raw.count("\n") and n >= 3


def test_no_secret_reaches_stored_chunks(result):  # R-PRIV-01
    blob = json.dumps([c.text for c in result.chunks])
    assert "Hunter2Secret" not in blob and "sk-live-9f8a" not in blob


def test_unlisted_slack_channel_skipped_with_reason(result):  # R-PRIV-04
    reasons = {s["path"]: s["reason"] for s in result.skipped}
    assert "R-PRIV-04" in reasons["slack/dm-vsantos-jdoe.json"]
    assert not any("lunch" in c.text for c in result.chunks)


def test_binary_files_skipped_not_dropped(result):
    assert any(s["path"].endswith("logo.png") for s in result.skipped)


def test_graph_connects_ticket_to_model(result):
    assert result.graph.has_edge("ticket:DATA-201", "table:stg_meter_reads")


def test_citation_ids_are_unique(result):
    ids = [c.id for c in result.chunks]
    assert len(ids) == len(set(ids))
