FROM ghcr.io/astral-sh/uv:latest AS uv

FROM python:3.13-slim
COPY --from=uv /uv /uvx /bin/

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV UV_COMPILE_BYTECODE=1
ENV UV_LINK_MODE=copy

WORKDIR /opt/d2d
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN uv sync --frozen --no-dev && install -d -m 0555 /catalog

ENV PATH="/opt/d2d/.venv/bin:$PATH"
USER 65534:65534
ENTRYPOINT ["python", "-m", "d2d.core.isolated_worker"]
