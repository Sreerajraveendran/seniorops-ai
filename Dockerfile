# syntax=docker/dockerfile:1.10
# ---------- builder: resolve deps with uv (cached layer, rebuilt only when the lockfile changes)
FROM python:3.13-slim AS builder
COPY --from=ghcr.io/astral-sh/uv:0.11.23 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --frozen --no-dev --no-install-project

# ---------- runtime: slim, non-root, no build tooling
FROM python:3.13-slim AS runtime
LABEL org.opencontainers.image.title="seniorops-ai" \
      org.opencontainers.image.description="Model-agnostic AI senior DevOps engineer" \
      org.opencontainers.image.licenses="MIT"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH"
# Apply Debian security updates published since the base image was built (e.g. OpenSSL fixes),
# so the image scan doesn't wait for an upstream rebuild of python:3.13-slim.
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/*
RUN groupadd -g 10001 app && useradd -u 10001 -g app -s /usr/sbin/nologin -M app
WORKDIR /app
COPY --from=builder --chown=app:app /app/.venv /app/.venv
COPY --chown=app:app app ./app
COPY --chown=app:app knowledge ./knowledge
COPY --chown=app:app evals ./evals
COPY --chown=app:app alembic.ini ./
COPY --chown=app:app migrations ./migrations
USER 10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz',timeout=2).status==200 else 1)"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--timeout-graceful-shutdown", "30", "--no-server-header"]
