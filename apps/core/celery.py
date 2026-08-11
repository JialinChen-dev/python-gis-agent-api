import os
from dotenv import load_dotenv
from celery import Celery

load_dotenv()
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

if os.name == "nt":
    os.environ.setdefault("FORKED_BY_MULTIPROCESSING", "1")

app = Celery("remote_sensing")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()
