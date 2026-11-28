# Fake IEC 104 substation (for tests and demos)
FROM python:3.12-slim
WORKDIR /app
COPY simulator/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY simulator ./simulator
ENV PYTHONUNBUFFERED=1
EXPOSE 2404 8090
CMD ["python", "simulator/simulator.py", "--api-host", "0.0.0.0"]
