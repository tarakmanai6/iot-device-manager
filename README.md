# Virtual IoT Device Management

A platform that manages dozens to hundreds of **simulated connected devices** over a real IoT protocol (MQTT).
The device behaviour is simulated. The broker, ingestion pipeline, database, alerting and dashboard are real software components.

```
 Python simulators (1..N processes)          temperature sensors · smart meters · industrial controllers
        │  telemetry / heartbeats / acks / status (LWT)          ▲ commands
        ▼                                                         │
 ┌───────────────┐                                         ┌──────┴────────┐
 │ MQTT broker   │ ──────────── iot/devices/+/+ ─────────▶ │ FastAPI       │──▶ PostgreSQL
 │ (Mosquitto)   │ ◀────────── iot/devices/<id>/cmd ────── │ backend       │    history · state · alerts
 └───────────────┘                                         └──────┬────────┘
                                                                  │ REST + WebSocket
                                                           ┌──────▼────────┐
                                                           │ React         │ fleet status · charts
                                                           │ dashboard     │ remote commands · alerts
                                                           └───────────────┘
```

![Dashboard](docs/dashboard.png)

**Data flow:** devices publish telemetry to MQTT → the backend subscriber validates it, stores it in PostgreSQL, evaluates alert rules, and pushes live events to the dashboard over WebSocket. Commands go the other way: dashboard → REST API → broker → device → ack → dashboard.

## Quick start (Docker)

```bash
docker compose up --build
```

Open **http://localhost:8000**. The API docs (Swagger) are at **http://localhost:8000/docs**.

This starts Mosquitto, PostgreSQL 16, the backend (which also serves the built dashboard), and a simulator running 7 named devices.

**Scale it up:** each `load` replica adds 100 devices.

```bash
docker compose --profile load up -d --scale load=3     # +300 devices
```

## Run locally without Docker (dev mode)

Requirements: Python 3.11+, Node 18+, Mosquitto and PostgreSQL running locally.

```bash
# 1. database
createuser iot -P            # password: iot
createdb iot -O iot

# 2. broker
mosquitto -p 1883

# 3. backend
cd backend
pip install -r requirements.txt
uvicorn app:app --reload --port 8000

# 4. simulator (separate terminal)
cd simulator
pip install -r requirements.txt
python simulator.py                         # default fleet
python simulator.py --count 200 --failure-rate 0.003   # load test

# 5. dashboard with hot reload (separate terminal)
cd frontend
npm install
npm run dev                                  # http://localhost:5173 (proxies /api and /ws to :8000)
```

Configuration is through environment variables: `MQTT_HOST`, `MQTT_PORT`, `DATABASE_URL`, `RETENTION_HOURS`, `SIM_COUNT`, `SIM_FAILURE_RATE`.

## Project layout

```
simulator/simulator.py   virtual devices, failure injection, fleet manager
backend/app.py           REST + WebSocket API
backend/ingest.py        MQTT → queue → validate → PostgreSQL → alerts → live push; watchdog
backend/schemas.py       telemetry validation models, device catalogue, commands
backend/db.py            connection pool + schema (created automatically on startup)
frontend/src/            React dashboard (Vite + Recharts)
mosquitto/               broker config
docker-compose.yml
```

## Device types

| Type | Telemetry | Commands |
|---|---|---|
| Temperature sensor (every 5 s, battery) | temperature, humidity, battery | calibrate, replace_battery |
| Smart meter (every 5 s) | power_kw, voltage, current, frequency, energy_kwh, relay_closed | connect, disconnect |
| Industrial controller (every 3 s + **heartbeat every 2 s**) | state RUNNING/STOPPED/FAULT, speed_rpm, setpoint_rpm, motor_temp, pressure_bar, error_code | start, stop, set_speed, reset_fault |

All devices also support `ping`, `reboot`, `set_interval`, `inject_fault` and `clear_fault`.

## MQTT topics

| Topic | Direction | Payload |
|---|---|---|
| `iot/devices/<id>/status` | device → broker (retained, also the Last Will) | `{online, type, name, fw, interval, ts}` |
| `iot/devices/<id>/telemetry` | device → backend | `{ts, seq, uptime, rssi, ...metrics}` |
| `iot/devices/<id>/heartbeat` | controller → backend | `{ts, seq, state}` |
| `iot/devices/<id>/cmd` | backend → device | `{cmd_id, command, params}` |
| `iot/devices/<id>/ack` | device → backend | `{cmd_id, ok, message, ts}` |
| `iot/sim/create` | backend → simulators (shared subscription: exactly one process spawns it) | `{id, type, name}` |
| `iot/sim/delete` | backend → simulators | `{id}` |

Each virtual device has **its own MQTT connection and Last Will**. If a device dies or loses the network, the broker publishes it as offline.

## Failures and alerting

Failures happen at random (`--failure-rate`), or on demand from the dashboard with **inject_fault**:

| Mode | What the device does | What the platform detects |
|---|---|---|
| `network` | link drops with no clean disconnect | broker fires the Last Will → **offline** alert (critical) |
| `stuck` | keeps sending the same frozen value | 6 identical readings → **stuck_sensor** alert |
| `spike` | sends physically impossible values | validation rejects them → **invalid_data** alert + `rejected_messages` row |
| `malformed` | sends broken JSON or wrong types | validation rejects them → **invalid_data** alert |
| `fault` (controllers) | trips into FAULT with an error code | **controller_fault** alert (critical) until `reset_fault` |

Business rules: high temperature (> 35 °C), low battery (< 15 %), voltage outside ±10 % of 230 V, meter overload (> 20 kW), motor overheat (> 85 °C), lost heartbeat (> 7 s), and devices that go silent without a Last Will (watchdog).
Alerts resolve automatically when the condition clears. They can be acknowledged from the dashboard. Commands with no ack within 10 s are marked `timeout`.

## REST API

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/stats` | fleet KPIs |
| GET | `/api/devices?type=&online=&q=` | list / filter devices |
| POST | `/api/devices` `{type, name}` | provision a new virtual device |
| DELETE | `/api/devices/{id}` | decommission |
| GET | `/api/devices/{id}/telemetry?minutes=15` | history |
| POST | `/api/devices/{id}/commands` `{command, params}` | send a remote command |
| GET | `/api/devices/{id}/commands` | command history and status |
| GET | `/api/devices/{id}/rejected` | rejected payloads with validation errors |
| GET | `/api/alerts?active=true` · POST `/api/alerts/{id}/ack` | alerts |
| GET | `/api/events` | event log |
| WS | `/ws` | live stream: `telemetry`, `heartbeat`, `device`, `alert`, `command`, `event` |

## Design notes

- **Ingestion never blocks the broker connection.** The MQTT thread only enqueues messages. A worker thread drains the queue in batches and writes telemetry with one batched `INSERT`. Tested with 127 devices at ~1,400 readings/min and the queue stayed at 0.
- **Validation is per device type** (Pydantic). Ranges are physical-plausibility limits, so a corrupt reading becomes an alert rather than a point in the history.
- **Retention:** telemetry older than `RETENTION_HOURS` is purged every 10 minutes. For long-term history, the `telemetry` table can be turned into a TimescaleDB hypertable with no code changes.
- **Ideas to extend it:** authentication (JWT) and roles, MQTT TLS with per-device credentials, OTA firmware-update commands, device groups and bulk commands, Grafana on the same PostgreSQL database.
