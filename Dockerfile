FROM python:3.13-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir . \
    && useradd --create-home --uid 1000 app \
    && install --directory --owner=app /data

USER app
ENV RUC_SCORE_HOME=/data TZ=Asia/Shanghai
VOLUME /data
EXPOSE 8765

HEALTHCHECK --interval=1m --timeout=5s --start-period=10s \
    CMD ["python", "-c", "import urllib.request as r; r.urlopen('http://127.0.0.1:8765/static/icon.svg', timeout=4)"]

ENTRYPOINT ["ruc-score"]
CMD ["web", "--host", "0.0.0.0", "--no-browser"]
