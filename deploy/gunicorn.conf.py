# gunicorn -c deploy/gunicorn.conf.py wsgi:app
import multiprocessing
import os

bind = os.environ.get("PULSE_BIND", "127.0.0.1:8000")
workers = int(os.environ.get("PULSE_WORKERS", min(4, multiprocessing.cpu_count() * 2 + 1)))
timeout = 60
accesslog = "-"
errorlog = "-"
forwarded_allow_ips = os.environ.get("PULSE_FORWARDED_ALLOW_IPS", "127.0.0.1")
