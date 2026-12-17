"""
MQTT ingestion pipeline: subscribe -> queue -> validate -> persist -> evaluate alerts -> push live events.

The MQTT network thread only enqueues messages; a worker thread drains the
queue in batches so hundreds of devices can report without blocking the broker
connection, and telemetry is written to PostgreSQL with one batched INSERT.
"""
import asyncio
import json
import logging
import os
import queue
import threading
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime, timezone

import paho.mqtt.client as mqtt
from fastapi.encoders import jsonable_encoder
from pydantic import ValidationError

from db import Jsonb, execute, pool, query
from schemas import TELEMETRY_MODELS, Heartbeat

log = logging.getLogger("ingest")

BROKER_HOST = os.getenv("MQTT_HOST", "localhost")
BROKER_PORT = int(os.getenv("MQTT_PORT", "1883"))
PREFIX = os.getenv("MQTT_PREFIX", "iot")
RETENTION_HOURS = float(os.getenv("RETENTION_HOURS", "24"))
COMMAND_TIMEOUT = 10        # s without ack -> timeout
HEARTBEAT_TIMEOUT = 7       # s without heartbeat (controllers send every 2 s)
STUCK_WINDOW = 6            # identical consecutive readings -> stuck sensor
PRIMARY_METRIC = {"temperature_sensor": "temperature", "smart_meter": "voltage",
                  "industrial_controller": "motor_temp"}


def ts_from(epoch: float) -> datetime:
    return datetime.fromtimestamp(epoch, tz=timezone.utc)


# --------------------------------------------------------------------------- #
# WebSocket fan-out
# --------------------------------------------------------------------------- #
class Hub:
    def __init__(self):
        self.clients = set()
        self.loop: asyncio.AbstractEventLoop | None = None

    async def _send_all(self, msg):
        for ws in list(self.clients):
            try:
                await ws.send_json(msg)
            except Exception:
                self.clients.discard(ws)

    def broadcast(self, kind, data):
        """Thread-safe; called from the ingestion worker."""
        if self.loop and self.clients:
            msg = {"kind": kind, "data": jsonable_encoder(data)}
            asyncio.run_coroutine_threadsafe(self._send_all(msg), self.loop)


hub = Hub()


def add_event(device_id, level, message):
    row = query("INSERT INTO events(device_id, level, message) VALUES (%s,%s,%s) RETURNING *",
                (device_id, level, message), one=True)
    hub.broadcast("event", row)


# --------------------------------------------------------------------------- #
# Alerts
# --------------------------------------------------------------------------- #
class Alerts:
    def __init__(self):
        self.active: dict[tuple[str, str], int] = {}
        self.lock = threading.Lock()

    def load(self):
        for r in query("SELECT id, device_id, rule FROM alerts WHERE resolved_at IS NULL"):
            self.active[(r["device_id"], r["rule"])] = r["id"]

    def raise_(self, device_id, rule, severity, message):
        with self.lock:
            if (device_id, rule) in self.active:
                return
            row = query("""INSERT INTO alerts(device_id, rule, severity, message)
                           VALUES (%s,%s,%s,%s) RETURNING *""", (device_id, rule, severity, message), one=True)
            self.active[(device_id, rule)] = row["id"]
        hub.broadcast("alert", row)
        add_event(device_id, severity, f"ALERT {message}")

    def resolve(self, device_id, rule):
        with self.lock:
            alert_id = self.active.pop((device_id, rule), None)
        if alert_id is None:
            return
        row = query("UPDATE alerts SET resolved_at=now() WHERE id=%s RETURNING *", (alert_id,), one=True)
        hub.broadcast("alert", row)
        add_event(device_id, "info", f"Resolved: {row['message']}")

    def set(self, condition, device_id, rule, severity, message):
        if condition:
            self.raise_(device_id, rule, severity, message)
        else:
            self.resolve(device_id, rule)

    def clear_device(self, device_id):
        with self.lock:
            keys = [k for k in self.active if k[0] == device_id]
            for k in keys:
                self.active.pop(k)
        execute("UPDATE alerts SET resolved_at=now() WHERE device_id=%s AND resolved_at IS NULL", (device_id,))


alerts = Alerts()


def evaluate_rules(device_id, dtype, t):
    """Business rules on *valid* telemetry."""
    a = alerts.set
    if dtype == "temperature_sensor":
        a(t["temperature"] > 35, device_id, "high_temperature", "warning",
          f"High temperature {t['temperature']} °C")
        a(t["battery"] < 15, device_id, "low_battery", "warning", f"Low battery {t['battery']} %")
    elif dtype == "smart_meter":
        v = t["voltage"]
        a(v < 207 or v > 253, device_id, "voltage_out_of_range", "critical", f"Voltage out of tolerance {v} V")
        a(t["power_kw"] > 20, device_id, "overload", "warning", f"Overload {t['power_kw']} kW")
    elif dtype == "industrial_controller":
        a(t["state"] == "FAULT", device_id, "controller_fault", "critical",
          f"Controller FAULT {t.get('error_code') or ''}".strip())
        a(t["motor_temp"] > 85, device_id, "motor_overheat", "warning", f"Motor temperature {t['motor_temp']} °C")


# --------------------------------------------------------------------------- #
# Ingestion worker
# --------------------------------------------------------------------------- #
class Ingestor:
    def __init__(self):
        self.q: queue.Queue = queue.Queue(maxsize=50_000)
        self.types: dict[str, str] = {}             # device_id -> type
        self.recent = defaultdict(lambda: deque(maxlen=STUCK_WINDOW))
        self.stats = {"received": 0, "stored": 0, "rejected": 0}
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                  client_id=f"device-manager-{uuid.uuid4().hex[:6]}")
        self.client.on_connect = self._on_connect
        self.client.on_message = lambda c, u, m: self._enqueue(m)
        self.client.reconnect_delay_set(1, 10)

    # ---- MQTT ------------------------------------------------------------- #
    def _on_connect(self, client, userdata, flags, reason_code, properties):
        client.subscribe(f"{PREFIX}/devices/+/+", qos=1)
        log.info("connected to MQTT %s:%s", BROKER_HOST, BROKER_PORT)

    def _enqueue(self, msg):
        try:
            self.q.put_nowait((msg.topic, msg.payload, time.time()))
        except queue.Full:
            log.warning("ingest queue full, dropping %s", msg.topic)

    def publish(self, topic, payload, retain=False):
        body = payload if isinstance(payload, (bytes, str)) else json.dumps(payload)
        self.client.publish(f"{PREFIX}/{topic}", body, qos=1, retain=retain)

    def start(self):
        for r in query("SELECT id, type FROM devices"):
            self.types[r["id"]] = r["type"]
        alerts.load()
        threading.Thread(target=self._worker, daemon=True, name="ingest").start()
        self.client.connect_async(BROKER_HOST, BROKER_PORT, keepalive=30)
        self.client.loop_start()

    def stop(self):
        self.client.loop_stop()
        self.client.disconnect()

    # ---- worker ----------------------------------------------------------- #
    def _worker(self):
        while True:
            batch = [self.q.get()]
            while len(batch) < 1000:
                try:
                    batch.append(self.q.get_nowait())
                except queue.Empty:
                    break
            try:
                self._process(batch)
            except Exception:
                log.exception("batch failed")

    def _process(self, batch):
        rows, latest = [], {}
        for topic, payload, received in batch:
            parts = topic.split("/")
            if len(parts) != 4:
                continue
            device_id, kind = parts[2], parts[3]
            self.stats["received"] += 1
            try:
                if kind == "status":
                    self._status(device_id, payload)
                elif kind == "telemetry":
                    t = self._telemetry(device_id, payload)
                    if t is not None:
                        rows.append((device_id, ts_from(t["ts"]), Jsonb(t)))
                        latest[device_id] = t
                elif kind == "heartbeat":
                    self._heartbeat(device_id, payload)
                elif kind == "ack":
                    self._ack(payload)
            except Exception:
                log.exception("failed to handle %s", topic)

        if rows:
            with pool.connection() as conn, conn.transaction():
                with conn.cursor() as cur:
                    cur.executemany("INSERT INTO telemetry(device_id, ts, data) VALUES (%s,%s,%s)", rows)
                    cur.executemany("""UPDATE devices SET last_telemetry=%s, last_seen=%s, online=TRUE,
                                       updated_at=now() WHERE id=%s""",
                                    [(Jsonb(t), ts_from(t["ts"]), d) for d, t in latest.items()])
            self.stats["stored"] += len(rows)
            for d, t in latest.items():
                hub.broadcast("telemetry", {"device_id": d, "data": t})

    def _status(self, device_id, payload):
        if not payload:  # empty retained message = decommissioned
            execute("DELETE FROM devices WHERE id=%s", (device_id,))
            self.types.pop(device_id, None)
            alerts.clear_device(device_id)
            hub.broadcast("device_removed", {"id": device_id})
            return
        s = json.loads(payload)
        online = bool(s.get("online"))
        prev = query("SELECT online FROM devices WHERE id=%s", (device_id,), one=True)
        row = query("""
            INSERT INTO devices(id, name, type, fw, online, interval_s, last_seen)
            VALUES (%(id)s, %(name)s, %(type)s, %(fw)s, %(online)s, %(interval)s, CASE WHEN %(online)s THEN now() END)
            ON CONFLICT (id) DO UPDATE SET name=EXCLUDED.name, type=EXCLUDED.type, fw=EXCLUDED.fw,
                online=EXCLUDED.online, interval_s=EXCLUDED.interval_s, updated_at=now(),
                last_seen=COALESCE(EXCLUDED.last_seen, devices.last_seen)
            RETURNING *""",
                    {"id": device_id, "name": s.get("name") or device_id, "type": s.get("type"),
                     "fw": s.get("fw"), "online": online, "interval": s.get("interval")}, one=True)
        self.types[device_id] = row["type"]
        if prev is None:
            add_event(device_id, "info", f"Device registered: {row['name']} ({row['type']})")
        if prev is None or prev["online"] != online:
            add_event(device_id, "info" if online else "warning", "Online" if online else "Offline")
        alerts.set(not online, device_id, "offline", "critical", f"{row['name']} is offline")
        if not online:
            alerts.resolve(device_id, "heartbeat_lost")  # superseded by the offline alert
        hub.broadcast("device", row)

    def _telemetry(self, device_id, payload):
        dtype = self.types.get(device_id)
        model = TELEMETRY_MODELS.get(dtype)
        if not model:
            return None  # unknown device; its retained status will register it
        try:
            t = model.model_validate_json(payload).model_dump(exclude_none=False)
        except ValidationError as e:
            self.stats["rejected"] += 1
            err = "; ".join(f"{'.'.join(map(str, x['loc'])) or 'payload'}: {x['msg']}" for x in e.errors()[:3])
            execute("INSERT INTO rejected_messages(device_id, payload, error) VALUES (%s,%s,%s)",
                    (device_id, payload.decode(errors="replace")[:2000], err))
            alerts.raise_(device_id, "invalid_data", "warning", f"Invalid telemetry: {err}")
            return None
        alerts.resolve(device_id, "invalid_data")
        alerts.resolve(device_id, "offline")
        # stuck-sensor detection: N identical readings of the primary metric
        metric = PRIMARY_METRIC.get(dtype)
        hist = self.recent[device_id]
        hist.append(t.get(metric))
        alerts.set(len(hist) == STUCK_WINDOW and len(set(hist)) == 1, device_id, "stuck_sensor", "warning",
                   f"Sensor stuck: {metric} = {t.get(metric)} for {STUCK_WINDOW} readings")
        evaluate_rules(device_id, dtype, t)
        return t

    def _heartbeat(self, device_id, payload):
        hb = Heartbeat.model_validate_json(payload)
        execute("UPDATE devices SET last_heartbeat=%s WHERE id=%s", (ts_from(hb.ts), device_id))
        alerts.resolve(device_id, "heartbeat_lost")
        hub.broadcast("heartbeat", {"device_id": device_id, "ts": hb.ts, "state": hb.state})

    def _ack(self, payload):
        a = json.loads(payload)
        row = query("""UPDATE commands SET status=%s, message=%s, acked_at=now()
                       WHERE cmd_id=%s RETURNING *""",
                    ("ok" if a.get("ok") else "failed", a.get("message"), a.get("cmd_id")), one=True)
        if row:
            hub.broadcast("command", row)


ingestor = Ingestor()


# --------------------------------------------------------------------------- #
# Watchdog: stale devices, lost heartbeats, command timeouts, retention
# --------------------------------------------------------------------------- #
async def watchdog():
    last_cleanup = 0.0
    while True:
        await asyncio.sleep(3)
        try:
            await asyncio.to_thread(_watchdog_pass)
            if time.time() - last_cleanup > 600:
                last_cleanup = time.time()
                await asyncio.to_thread(
                    execute, "DELETE FROM telemetry WHERE ts < now() - make_interval(secs => %s)",
                    (RETENTION_HOURS * 3600,))
        except Exception:
            log.exception("watchdog pass failed")


def _watchdog_pass():
    # devices that stopped talking without a Last-Will (e.g. network partition)
    for d in query("""SELECT * FROM devices WHERE online AND last_seen IS NOT NULL
                      AND last_seen < now() - make_interval(secs => 3 * COALESCE(interval_s, 5) + 15)"""):
        execute("UPDATE devices SET online=FALSE WHERE id=%s", (d["id"],))
        d["online"] = False
        add_event(d["id"], "warning", "Offline (no data received)")
        alerts.raise_(d["id"], "offline", "critical", f"{d['name']} is offline")
        hub.broadcast("device", d)
    # controllers that are online but stopped sending heartbeats
    for d in query("""SELECT id, name FROM devices WHERE online AND type='industrial_controller'
                      AND last_heartbeat < now() - make_interval(secs => %s)""", (HEARTBEAT_TIMEOUT,)):
        alerts.raise_(d["id"], "heartbeat_lost", "critical", f"Heartbeat lost: {d['name']}")
    # commands never acknowledged
    for c in query("""UPDATE commands SET status='timeout', message='no response from device'
                      WHERE status='sent' AND sent_at < now() - make_interval(secs => %s) RETURNING *""",
                   (COMMAND_TIMEOUT,)):
        hub.broadcast("command", c)
