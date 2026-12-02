from datetime import datetime, timedelta

from airflow import DAG
from airflow.operators.bash import BashOperator

default_args = {"retries": 3, "retry_delay": timedelta(minutes=20)}

with DAG(
    dag_id="daily_load",
    schedule="0 6 * * *",
    start_date=datetime(2024, 3, 1),
    catchup=False,
    default_args=default_args,
) as dag:
    pull = BashOperator(task_id="pull_vendor_files", bash_command="python scripts/pull_vendor.py --days 2")
    stage = BashOperator(task_id="stg_meter_reads", bash_command="dbt run --select stg_meter_reads")
    capacity = BashOperator(task_id="fct_capacity", bash_command="dbt run --select fct_capacity")
    snow = BashOperator(task_id="fct_snow_loss", bash_command="dbt run --select fct_snow_loss")

    pull >> stage >> [capacity, snow]
