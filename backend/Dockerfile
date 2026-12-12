# Deliberately no `# syntax=` pragma and no `RUN --mount` (cache/bind): that
# directive fetches a frontend image from Docker Hub, which is unreachable
# from this machine, and Railway's builder rejects non-cache mount types and
# untagged cache-mount ids outright. Plain COPY + RUN works everywhere.

# Astral's uv image ships uv and CPython together, so the toolchain in the
# container is the same one used locally.
FROM ghcr.io/astral-sh/uv:python3.14-trixie-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app


# ---------------------------------------------------------------------------
# deps — resolved separately so application edits do not invalidate the layer
# ---------------------------------------------------------------------------
FROM base AS deps

COPY pyproject.toml uv.lock /app/
RUN uv sync --locked --no-install-project --all-extras


# ---------------------------------------------------------------------------
# development — source is bind-mounted at runtime, so autoreload works
# ---------------------------------------------------------------------------
FROM deps AS dev

COPY --from=deps /app/.venv /app/.venv
COPY . /app

RUN uv sync --locked --all-extras

EXPOSE 8000
CMD ["uvicorn", "screening.api.main:app", "--host", "0.0.0.0", "--port", "8000", "--reload"]


# ---------------------------------------------------------------------------
# production — no build tooling, no source mount, unprivileged user
# ---------------------------------------------------------------------------
FROM base AS production

RUN groupadd --system --gid 1001 app \
    && useradd --system --uid 1001 --gid app --create-home app

COPY --from=deps --chown=app:app /app/.venv /app/.venv
COPY --chown=app:app pyproject.toml uv.lock alembic.ini /app/
COPY --chown=app:app alembic /app/alembic
COPY --chown=app:app src /app/src

RUN uv sync --locked --no-editable --all-extras

USER app
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"

CMD ["uvicorn", "screening.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
