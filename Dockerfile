# syntax=docker/dockerfile:1.7
FROM ghcr.io/astral-sh/uv:latest AS uv

FROM python:3.13-slim

COPY --from=uv /uv /uvx /bin/
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/d2d-venv

WORKDIR /opt/d2d
COPY pyproject.toml uv.lock README.md ./
COPY src ./src

RUN uv sync --frozen --no-dev --extra mcp --no-editable \
    && install -d -o 10001 -g 10001 -m 0750 /data /data/auth \
    && chmod -R a=rX /opt/d2d /opt/d2d-venv

COPY docker/local-entrypoint.sh /usr/local/bin/d2d-local-entrypoint
RUN chmod 0555 /usr/local/bin/d2d-local-entrypoint

ENV PATH="/opt/d2d-venv/bin:${PATH}" \
    D2D_DATA_DIR=/data \
    D2D_CATALOG=/data/analytics.duckdb

USER 10001:10001
EXPOSE 8765
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=5 \
  CMD python -c "import socket; s=socket.create_connection(('127.0.0.1',8765),2); s.close()" || exit 1

ENTRYPOINT ["/usr/local/bin/d2d-local-entrypoint"]
