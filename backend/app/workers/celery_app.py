"""Background worker entry point.

Start a worker with:  celery -A app.workers.celery_app worker --loglevel=info
"""

from celery import Celery

from app.core.config import get_settings

_settings = get_settings()

celery_app = Celery("supportiq", broker=_settings.redis_url, include=["app.workers.tasks"])
celery_app.conf.update(
    task_acks_late=True,  # a job is acknowledged only after it finishes
    worker_prefetch_multiplier=1,  # long jobs must not hog a worker
    task_time_limit=900,
    task_soft_time_limit=840,
    task_serializer="json",
    accept_content=["json"],
    result_backend=None,
)
