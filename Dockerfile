FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd -m -u 10001 asset && mkdir /data && chown asset:asset /data
COPY backend ./backend
COPY frontend ./frontend
USER asset
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=3).read()"
CMD ["uvicorn","backend.app:app","--host","0.0.0.0","--port","8000","--workers","1","--no-access-log"]
