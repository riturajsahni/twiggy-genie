FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY twiggy ./twiggy
COPY static ./static
COPY data ./data
RUN mkdir -p /app/runtime && useradd --create-home --uid 10001 twiggy && chown -R twiggy:twiggy /app
USER twiggy
ENV PORT=8000 TWIGGY_DB=/app/runtime/twiggy.sqlite3
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:'+__import__('os').environ['PORT']+'/api/health')"
CMD ["sh","-c","uvicorn twiggy.app:app --host 0.0.0.0 --port ${PORT}"]
