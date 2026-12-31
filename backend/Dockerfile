# Build dependencies in an isolated stage; keep pip and build-time files
# out of the runtime image. Pin application dependencies in requirements.txt.
FROM python:3.12-slim AS builder

ENV VIRTUAL_ENV=/opt/venv
ENV PATH="/opt/venv/bin:${PATH}"
ENV PIP_DISABLE_PIP_VERSION_CHECK=1
ENV PIP_NO_CACHE_DIR=1

WORKDIR /build
RUN python -m venv "${VIRTUAL_ENV}"

COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir --no-compile --disable-pip-version-check -r requirements.txt


# Runtime image: minimal, non-root, and compatible with Compose read_only/tmpfs.
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:${PATH}"

WORKDIR /app

# Stable numeric IDs make ownership predictable across hosts and orchestrators.
RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app \
        --home-dir /nonexistent --no-create-home \
        --shell /usr/sbin/nologin app \
    && install -d --owner=10001 --group=10001 /app

COPY --from=builder /opt/venv /opt/venv
COPY --chown=10001:10001 backend/app ./app
COPY --chown=10001:10001 runtime ./runtime

USER 10001:10001

EXPOSE 8000

# Keep one worker: the FastAPI lifespan currently starts an in-process expiry
# loop. Scale API workers only after moving that loop to a singleton worker.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
