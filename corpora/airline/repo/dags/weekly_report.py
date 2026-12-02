from datetime import datetime, timedelta

from airflow import DAG
from airflow.operators.bash import BashOperator

default_args = {"retries": 1, "retry_delay": timedelta(minutes=15)}

with DAG(
    dag_id="weekly_commercial_report",
    schedule="0 7 * * 1",
    start_date=datetime(2024, 1, 8),
    catchup=False,
    default_args=default_args,
) as dag:
    bookings = BashOperator(task_id="stg_bookings", bash_command="dbt run --select stg_bookings")
    weekly = BashOperator(task_id="rpt_weekly_bookings", bash_command="dbt run --select rpt_weekly_bookings")
    routes = BashOperator(task_id="fct_route_revenue", bash_command="dbt run --select fct_route_revenue")
    loyalty = BashOperator(task_id="fct_loyalty_segments", bash_command="dbt run --select fct_loyalty_segments")
    email = BashOperator(task_id="email_report", bash_command="python scripts/email_report.py --lookback-weeks 8")

    bookings >> [weekly, routes, loyalty]
    weekly >> email
