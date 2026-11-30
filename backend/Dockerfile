FROM python:3.13-slim AS deps

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Resolve dependencies from pyproject.toml, then drop the installed module copies:
# the runtime imports the source tree, which also holds alembic.ini, migrations,
# vendor schemas and examples read at runtime. The REC selector (`recommendation`
# build context, see compose.yml) stays installed as a package.
RUN python -m venv /opt/venv
COPY . /src
COPY --from=recommendation . /rec
RUN /opt/venv/bin/pip install /src /rec \
    && /opt/venv/bin/pip uninstall --yes local-llm-compass-backend
COPY --from=agent . /agent
COPY --from=install_scripts build-agent-install.py /build-agent-install.py
# scripts/release.py passes the commit time so the served agent wheel is byte-reproducible;
# declared here, after the dependency layers, so a new value does not reinstall them.
ARG SOURCE_DATE_EPOCH
RUN /opt/venv/bin/python /build-agent-install.py --agent /agent --output /opt/agent-install


FROM python:3.13-slim

ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN groupadd --system --gid 10001 compass \
    && useradd --system --uid 10001 --gid compass --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin compass

COPY --from=deps /opt/venv /opt/venv
COPY --from=deps /opt/agent-install /opt/agent-install
ENV AGENT_INSTALL_ASSETS=/opt/agent-install
# REC-06 platform catalog with its license snapshots (checked by SHA-256 at load).
COPY --from=recommendation contracts/rec06 /opt/compass/rec06
ENV REC08_PLATFORMS_PATH=/opt/compass/rec06/catalog.json
WORKDIR /app
# Source stays root-owned so the service user cannot modify it.
COPY . /app

# Private adapter and uploaded-dataset stores; a fresh named volume copies this owner and mode
# (compose.yml run_artifacts, dataset_uploads).
RUN install -d -o compass -g compass -m 0700 /var/lib/compass/artifacts /app/dataset-uploads
USER compass:compass
EXPOSE 8000
ENTRYPOINT ["/app/docker-entrypoint.sh"]
