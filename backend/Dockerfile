# Backend image: used by both the API and the Celery worker (the command differs).
FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt ./
RUN pip install -r requirements.txt

# Run as an unprivileged user; uploads are written to a volume owned by this user.
RUN useradd --create-home --uid 10001 supportiq \
    && mkdir -p /app/uploads \
    && chown -R supportiq:supportiq /app/uploads

COPY app ./app
COPY alembic ./alembic
COPY alembic.ini ./
COPY seed ./seed

USER supportiq
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"

# Migrations run before the API starts, so a fresh database is ready on first boot.
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:create_app --factory --host 0.0.0.0 --port 8000 --proxy-headers"]
