# Image of the minimal connector. Build from the repository root:
#   docker build -f examples/minimal_connector/Dockerfile -t silon-minimal-connector .
# The example installs the library from this checkout. A connector in its own repository
# depends on a tagged version instead:
#   "silon-mcp @ git+https://github.com/Silon-Oy/silon-mcp-base@v0.1.0"

# --- Build: install the library and its locked dependencies into /app/.venv.
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.10.9 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0
WORKDIR /app
# Only named paths are copied (an allowlist); .dockerignore is the second layer.
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

# --- Runtime: the virtual environment and the connector, run as a non-root user.
FROM python:3.12-slim
RUN useradd --uid 1000 --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin app \
    && mkdir -p /data \
    && chown app:app /data
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY examples/minimal_connector/connector.py ./connector.py
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=8000 \
    DATA_DIR=/data
USER app
EXPOSE 8000
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"]
CMD ["python", "connector.py"]
