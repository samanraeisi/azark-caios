FROM python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34

ARG INSTALL_TABPFN=1

LABEL azark.managed="true" \
      azark.subsystem="atlas_tabular_sandbox" \
      azark.tabpfn_installed="${INSTALL_TABPFN}"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HOME=/home/agent \
    TMPDIR=/tmp \
    TABPFN_MODEL_CACHE_DIR=/opt/tabpfn_cache \
    TABPFN_DISABLE_TELEMETRY=1

RUN apt-get update && apt-get install -y --no-install-recommends \
        libgomp1 \
        gcc \
        g++ \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.lock requirements-tabpfn.lock /tmp/
RUN if [ "$INSTALL_TABPFN" = "1" ]; then \
        pip install --no-cache-dir --require-hashes --extra-index-url https://download.pytorch.org/whl/cpu -r /tmp/requirements-tabpfn.lock; \
    else \
        pip install --no-cache-dir --require-hashes -r /tmp/requirements.lock; \
    fi

# Create non-root unprivileged agent user matching AZARK AG-03 uid/gid=1000
RUN groupadd -g 1000 agent && \
    useradd -m -u 1000 -g 1000 -s /bin/sh agent && \
    mkdir -p /app /data/input /artifacts /opt/tabpfn_cache && \
    chown -R root:root /app

COPY --chown=root:root runner.py /app/runner.py
RUN chmod 755 /app/runner.py

USER 1000:1000
WORKDIR /tmp
ENTRYPOINT ["python", "/app/runner.py"]
