# Payment Service (LAB3, LAB5): FastAPI, dane w SQLite na wolumenie /data, producent i konsument zdarzeń RabbitMQ.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

# /data: punkt montowania wolumenu z plikiem SQLite (DATABASE_PATH), własność appusera jak w scooter-service.
RUN adduser --disabled-password --gecos "" appuser \
    && mkdir -p /data \
    && chown -R appuser:appuser /app /data
USER appuser

EXPOSE 8102

CMD ["python", "-m", "uvicorn", "app.main:app", "--timeout-keep-alive", "65", "--host", "0.0.0.0", "--port", "8102"]
