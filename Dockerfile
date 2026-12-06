FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LOOM_STOREFRONT_DB=/tmp/storefront.db \
    LOOM_CACHE_DIR=/tmp/loom-storefront-cache
COPY pyproject.toml ./
COPY storefront ./storefront
RUN pip install --no-cache-dir .
EXPOSE 8090
CMD ["sh", "-c", "uvicorn storefront.app:app --host 0.0.0.0 --port ${PORT:-8090}"]
