# Python 3.12 slim base
FROM python:3.12-slim

WORKDIR /app

# Build tools for packages without wheels (lxml fallback, native extensions)
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    g++ \
    libxml2-dev \
    libxslt1-dev \
    && rm -rf /var/lib/apt/lists/*

# Copy requirements first for better layer caching
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy source code
COPY src/ ./src/
COPY pyproject.toml .
COPY README.md .

ENV PYTHONPATH=/app/src
ENV PYTHONUNBUFFERED=1
# Bind the web UI on all container interfaces; publish the port to the host
# on 127.0.0.1 only (see docker-compose.yml) to keep it local.
ENV WEB_HOST=0.0.0.0
ENV WEB_PORT=8000

# Run as a non-root user. Pre-create writable output dirs and hand them over.
RUN mkdir -p data reports logs \
    && useradd --create-home --uid 10001 appuser \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

# Liveness: the package imports cleanly (catches a broken image/dep early).
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import stock_analysis"]

# Default command: local web UI. For CLI runs use
#   docker compose run --rm app python -m stock_analysis.main AAPL
CMD ["python", "-m", "stock_analysis.web"]
