# Base images are pinned by multi-platform index digest (resolved 2026-12-06 from the
# registries; update procedure: docs/OPERATIONS.md "Updating base images").
#   ghcr.io/astral-sh/uv:0.9.26  (index: linux/amd64, linux/arm64)
#   python:3.12-slim             (index: Debian 13, Python 3.12.16; amd64, arm64 and others)
FROM ghcr.io/astral-sh/uv:0.9.26@sha256:9a23023be68b2ed09750ae636228e903a54a05ea56ed03a934d00fe9fbeded4b AS uv
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS builder
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_PYTHON_DOWNLOADS=0 UV_COMPILE_BYTECODE=1
COPY pyproject.toml uv.lock README.md LICENSE NOTICE ./
COPY src/ ./src/
RUN uv sync --locked --no-dev --no-editable
# Third-party notices for exactly the installed runtime environment (M09.2).
COPY scripts/third_party_notices.py /tmp/third_party_notices.py
RUN mkdir -p /app/licenses \
    && /app/.venv/bin/python /tmp/third_party_notices.py \
        --apache-license LICENSE --python-license /usr/local/lib/python3.12/LICENSE.txt \
        > /app/licenses/THIRD_PARTY_NOTICES.txt

FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
LABEL org.opencontainers.image.title="ZeroCost LLM Gateway" \
      org.opencontainers.image.description="OpenAI-compatible gateway for free-tier LLM providers with explicit cost controls" \
      org.opencontainers.image.version="0.1.0" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.source="https://github.com/Arnaudtav42/LLM-gateway" \
      org.opencontainers.image.base.name="docker.io/library/python:3.12-slim"
WORKDIR /app
# Security updates pinned above the base image (M07.2, M09.1). The unused base-image pip
# (site-packages, entry points and the ensurepip wheel) is removed: the application venv
# has no pip and nothing at runtime installs packages (M09.2).
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libzstd1=1.5.7+dfsg-1+deb13u1 \
        'login.defs=1:4.17.4-2+deb13u1' \
        'passwd=1:4.17.4-2+deb13u1' \
        libssl3t64=3.5.10-1~deb13u1 \
        openssl=3.5.10-1~deb13u1 \
        openssl-provider-legacy=3.5.10-1~deb13u1 \
    && rm -rf /var/lib/apt/lists/* \
    && rm -rf /usr/local/lib/python3.12/site-packages/pip \
        /usr/local/lib/python3.12/site-packages/pip-*.dist-info \
        /usr/local/lib/python3.12/ensurepip/_bundled/pip-*.whl \
        /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.12 \
    && useradd --system --uid 10001 --no-create-home gateway \
    && mkdir -p /app/data /app/licenses \
    && chown 10001 /app/data && chmod 0700 /app/data \
    && dpkg-query -W -f='${Package}\t${Version}\t${source:Package}\t${source:Version}\n' \
        | sort > /app/licenses/DEBIAN_PACKAGES.tsv
COPY --from=builder /app/.venv /app/.venv
COPY --from=builder /app/licenses/THIRD_PARTY_NOTICES.txt /app/licenses/
COPY LICENSE NOTICE /app/
COPY packaging/SOURCES.txt /app/licenses/
ENV PATH="/app/.venv/bin:$PATH" ZEROCOST_QUOTA_DATABASE=/app/data/quotas.sqlite3
USER gateway
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).read()"]
CMD ["uvicorn", "zerocost_gateway.main:app", "--host", "0.0.0.0", "--port", "8000"]
