"""Run Acadexa scheduled notification checks every minute.

Start the web app separately with: python app.py
Start this worker separately with: python notification_worker.py
"""
import time
from app import app, run_notification_jobs

while True:
    try:
        with app.app_context():
            run_notification_jobs()
    except Exception:
        app.logger.exception("Acadexa notification worker cycle failed")
    time.sleep(60)
