FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    QIANJI_DB_PATH=/data/qianji.db \
    QIANJI_HOST=0.0.0.0 \
    QIANJI_PORT=50011

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY qianji_api ./qianji_api

VOLUME ["/data"]
EXPOSE 50011

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,os;urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"QIANJI_PORT\",50011)}/livez',timeout=4)"

CMD ["python", "-m", "qianji_api", "serve"]
