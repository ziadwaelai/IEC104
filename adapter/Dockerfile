# IEC 104 adapter service. Build from the project root:
#   docker build -f adapter/Dockerfile -t iec104-adapter .
#   docker run -p 8080:8080 -v ./config:/app/config iec104-adapter
FROM python:3.12-slim
WORKDIR /app
COPY adapter/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY adapter ./adapter
COPY config ./config
ENV PYTHONUNBUFFERED=1
EXPOSE 8080
CMD ["python", "-m", "adapter", "--config", "config/adapter.yaml"]
