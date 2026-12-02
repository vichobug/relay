from datetime import datetime, timedelta

from airflow import DAG
from airflow.operators.bash import BashOperator

default_args = {"retries": 2, "retry_delay": timedelta(minutes=30)}

with DAG(
    dag_id="weekly_retrain",
    schedule="0 3 * * 1",
    start_date=datetime(2025, 6, 2),
    catchup=False,
    default_args=default_args,
) as dag:
    listens = BashOperator(task_id="stg_listens", bash_command="dbt run --select stg_listens")
    features = BashOperator(task_id="fct_listener_features", bash_command="dbt run --select fct_listener_features")
    labels = BashOperator(task_id="fct_churn_labels", bash_command="dbt run --select fct_churn_labels")
    train = BashOperator(task_id="train_churn_model", bash_command="python scripts/train_churn.py --min-auc 0.72")
    publish = BashOperator(task_id="publish_scores", bash_command="python scripts/publish_scores.py --top-pct 10")

    listens >> features >> labels >> train >> publish
