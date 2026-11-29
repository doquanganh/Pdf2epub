FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends poppler-utils pandoc fontconfig fonts-liberation \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENV DATA_DIR=/data PORT=8000 PYTHONUNBUFFERED=1
EXPOSE 8000
# one process: job state and running proofreads live in it; threads serve requests meanwhile
CMD gunicorn -w 1 --threads 16 --timeout 600 -b 0.0.0.0:${PORT} app:app
