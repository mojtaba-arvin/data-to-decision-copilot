FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /opt/d2d
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir . && install -d -m 0555 /catalog

USER 65534:65534
ENTRYPOINT ["python", "-m", "d2d.core.isolated_worker"]