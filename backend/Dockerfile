# ---------- build stage ----------
FROM python:3.14-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:0.12.18@sha256:3adc3706091ce7c2fe595e669628caedd6d951551b92b258b7e7dbe06d9440bc /uv /uvx /bin/

WORKDIR /project

ENV PYTHONDONTWRITEBYTECODE=1

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

# ---------- base stage ----------
FROM python:3.14-slim AS base

RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

# Disable pip, uv utilized
RUN python -m pip uninstall --yes --root-user-action=ignore pip

RUN useradd -m appuser

WORKDIR /project

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/project/.venv/bin:$PATH"

# ---------- image worker stage ----------
FROM base AS images-runtime

RUN apt-get update \
    && apt-get install -y --no-install-recommends libvips42t64 libheif-plugin-libde265 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /project/.venv /project/.venv

COPY app/ ./app/

USER appuser

CMD ["python","-m","app.workers.images"]

# ---------- runtime stage ----------
FROM base AS runtime

COPY --from=builder /project/.venv /project/.venv

COPY app/ ./app/
COPY alembic ./alembic/
COPY alembic.ini ./

USER appuser

EXPOSE 8000

CMD ["uvicorn","app.main:app","--host","0.0.0.0","--port","8000"]
