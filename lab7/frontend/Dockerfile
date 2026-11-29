# Frontend (LAB7): jedna strona HTML + mały serwer pośredniczący (biblioteka standardowa Pythona).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY server.py index.html ./

RUN adduser --disabled-password --gecos "" appuser && chown -R appuser:appuser /app
USER appuser

# Adres nasłuchiwania (FRONTEND_HOST=0.0.0.0) i adres bramki (GATEWAY_URL) przychodzą z compose.yaml.
EXPOSE 8090
CMD ["python", "server.py"]
