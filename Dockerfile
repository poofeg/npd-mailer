FROM python:3.14-alpine

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

RUN addgroup -S app && adduser -S app -G app \
    && pip install --no-cache-dir uv==0.9.5

# Сначала зависимости — слой кэшируется, пока не меняются pyproject.toml/uv.lock.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# README нужен build-backend'у uv_build: pyproject.toml ссылается на него в readme.
COPY --chown=app:app README.md ./
COPY --chown=app:app src ./src
RUN uv sync --frozen --no-dev

USER app
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)" || exit 1

CMD ["uvicorn", "npd_mailer.main:app", "--host", "0.0.0.0", "--port", "8000"]
