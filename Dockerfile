FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install '.[temporal]' && playwright install --with-deps chromium

COPY config ./config
RUN useradd --uid 10001 --create-home bridge && \
    mkdir -p /app/artifacts && chown -R bridge:bridge /app/artifacts
USER 10001

ENTRYPOINT ["legacy-bridge"]
CMD ["run", "--config", "/app/config/docker.yaml"]
