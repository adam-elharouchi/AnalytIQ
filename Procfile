web: gunicorn -c gunicorn.conf.py app:app
worker: celery -A workers.celery_app.celery_app worker --loglevel=info --concurrency=2 -Q celery,pdf_processing,ai_tasks,emails,student_extract
