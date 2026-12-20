# Multi-stage container image for advocu-mcp over stateless Streamable HTTP.
# Designed for `gcloud run deploy --source .` from the repository root.

FROM python:3.12-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN pip install --upgrade pip && \
    pip install ".[mcp,server]"


FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    PORT=8080

RUN groupadd --system --gid 10001 appuser && \
    useradd --system --uid 10001 --gid appuser --home-dir /nonexistent --shell /sbin/nologin appuser

COPY --from=builder /opt/venv /opt/venv

USER appuser

EXPOSE 8080

# advocu-mcp reads $PORT (default 8080) automatically and receives SIGTERM directly as PID 1.
ENTRYPOINT ["advocu-mcp"]
CMD ["--transport", "streamable-http", "--host", "0.0.0.0"]
