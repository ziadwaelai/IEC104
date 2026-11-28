# One image for both the adapter and the simulator
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY adapter ./adapter
COPY simulator ./simulator
COPY config ./config
ENV PYTHONUNBUFFERED=1
CMD ["python", "-m", "adapter", "--config", "config/adapter.docker.yaml"]
