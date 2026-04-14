import os
from airflow import DAG
from airflow.operators.bash import BashOperator
from datetime import datetime, timedelta

# Define the project root relative to this DAG file
DAG_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(DAG_DIR)

default_args = {
    'owner': 'airflow',
    'depends_on_past': False,
    'email_on_failure': False,
    'email_on_retry': False,
    'retries': 1,
    'retry_delay': timedelta(minutes=5),
}

with DAG(
    'sec_edgar_ticker_updater',
    default_args=default_args,
    description='A daily DAG to update SEC EDGAR CUSIP to Ticker mappings.',
    schedule_interval='0 2 * * *', # 2:00 AM UTC
    start_date=datetime(2023, 1, 1),
    catchup=False,
    tags=['finance', 'sec', 'edgar'],
) as dag:

    update_tickers_db = BashOperator(
        task_id='run_build_ticker_db',
        bash_command=f'python {os.path.join(PROJECT_ROOT, "build_ticker_db.py")}',
    )
    
    update_shares_outstanding = BashOperator(
        task_id='run_fetch_shares_incremental',
        bash_command=f'python {os.path.join(PROJECT_ROOT, "fetch_shares_outstanding.py")} --mode incremental',
    )
    
    update_tickers_db >> update_shares_outstanding
