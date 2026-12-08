FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY sql ./sql

RUN mkdir -p /app/data/locks /app/data/monitoring /app/logs

CMD ["python", "-m", "app.main", "run"]
