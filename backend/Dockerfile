FROM python:3.13-slim AS deps

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Resolve dependencies from pyproject.toml, then drop the installed module copies:
# the runtime imports the source tree, which also holds alembic.ini, migrations,
# vendor schemas and examples read at runtime.
RUN python -m venv /opt/venv
COPY . /src
RUN /opt/venv/bin/pip install /src \
    && /opt/venv/bin/pip uninstall --yes local-llm-compass-backend


FROM python:3.13-slim

ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN groupadd --system --gid 10001 compass \
    && useradd --system --uid 10001 --gid compass --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin compass

COPY --from=deps /opt/venv /opt/venv
WORKDIR /app
# Source stays root-owned so the service user cannot modify it.
COPY . /app

USER compass:compass
EXPOSE 8000
ENTRYPOINT ["/app/docker-entrypoint.sh"]
