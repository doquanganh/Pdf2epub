FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends poppler-utils pandoc fontconfig fonts-liberation \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENV JOBS_DIR=/data/jobs PORT=8000
VOLUME /data
EXPOSE 8000
# one process: job state is kept in memory; threads serve requests while jobs run
CMD ["gunicorn", "-w", "1", "--threads", "16", "--timeout", "600", "-b", "0.0.0.0:8000", "app:app"]
