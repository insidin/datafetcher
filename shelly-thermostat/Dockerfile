FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY shelly_thermostat ./shelly_thermostat

# One container, three processes (collector, controller, api) under a small supervisor.
CMD ["python", "-m", "shelly_thermostat", "all"]
