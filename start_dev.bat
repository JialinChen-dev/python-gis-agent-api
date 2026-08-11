@echo off
start "Celery Worker" cmd /k "python -m celery -A apps.core.celery worker -l info -c 2 --max-tasks-per-child 50"
timeout /t 2 /nobreak >nul
start "Django Runserver" cmd /k "python manage.py runserver --settings config.settings"
