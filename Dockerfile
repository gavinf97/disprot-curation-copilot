# The review app in a container. Use docker-compose.yml:
#
#   docker compose up --build        then open http://127.0.0.1:8765
#
# The app has no login, so compose publishes the port on 127.0.0.1 only. All data (snapshot, runs,
# review log, exports) stays in ./data on this computer, mounted at /app/data. Nothing is baked into
# the image but the code: no data/, private/ or .env (see .dockerignore).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DISPROT_CURATION_HOME=/app \
    DISPROT_CURATION_DATA=/app/data

WORKDIR /app
# Dependencies first, in their own layer, so a code change does not download them again.
COPY pyproject.toml README.md LICENSE ./
RUN mkdir -p src/disprot_curation \
    && touch src/disprot_curation/__init__.py \
    && pip install --no-cache-dir . \
    && pip uninstall --yes disprot-curation \
    && rm -rf src build
COPY src ./src
RUN pip install --no-cache-dir --no-deps . \
    && rm -rf build \
    && useradd --uid 10001 --user-group --no-create-home --home-dir /app --shell /usr/sbin/nologin review \
    && mkdir -p /app/data \
    && chown review:review /app/data

USER review
EXPOSE 8765

# urllib with no proxy: the check stays inside the container.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request as u; u.build_opener(u.ProxyHandler({})).open('http://127.0.0.1:8765/health', timeout=4)"]

# 0.0.0.0 inside the container only; docker-compose.yml publishes the port on 127.0.0.1.
CMD ["python", "-m", "disprot_curation.review.app", "--host", "0.0.0.0", "--port", "8765"]
