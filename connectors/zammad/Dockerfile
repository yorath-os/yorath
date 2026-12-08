# Zammad connector of Yorath (distribution.yaml connectors.zammad): an MCP server, not started by
# default (Compose profile zammad). Built from the repository root: docker compose builds it.
ARG PYTHON_IMAGE=python:3.14-slim
FROM ${PYTHON_IMAGE}
WORKDIR /app
COPY connectors/zammad/pyproject.toml ./
COPY connectors/zammad/src ./src
RUN pip install --no-cache-dir . && useradd --system --uid 10001 connector
USER connector
EXPOSE 8080
ENV YORATH_ZAMMAD_ALLOWED_HOSTS=connector-zammad:8080,connector-zammad
CMD ["yorath-connector-zammad"]
