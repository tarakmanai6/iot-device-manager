FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY simulator.py .
ENV PYTHONUNBUFFERED=1 SIM_STATE_FILE=/data/devices.json
RUN mkdir -p /data
CMD ["python", "simulator.py"]
