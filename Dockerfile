FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir . \
    && useradd --system --create-home --uid 10001 gateway \
    && mkdir /data && chown gateway /data
USER gateway
ENV HOST=0.0.0.0 PORT=8080 DB_PATH=/data/gateway.db OUT_DIR=/data/out
VOLUME /data
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s \
  CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ['PORT'], timeout=2)"
CMD ["redaction-gateway"]
