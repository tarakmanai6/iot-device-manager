"""
Virtual IoT Device Manager - REST + WebSocket API.

Run:  uvicorn app:app --host 0.0.0.0 --port 8000
Docs: http://localhost:8000/docs
"""
import asyncio
import logging
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from db import Jsonb, init_db, pool, query
from ingest import add_event, hub, ingestor, watchdog
from schemas import DEVICE_TYPES, CommandIn, NewDevice

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")
FRONTEND_DIR = Path(os.getenv("FRONTEND_DIR", Path(__file__).parent / "static"))
SHORT = {"temperature_sensor": "temp", "smart_meter": "meter", "industrial_controller": "plc"}


@asynccontextmanager
async def lifespan(app: FastAPI):
    await asyncio.to_thread(init_db)
    hub.loop = asyncio.get_running_loop()
    ingestor.start()
    task = asyncio.create_task(watchdog())
    yield
    task.cancel()
    ingestor.stop()
    pool.close()


app = FastAPI(title="Virtual IoT Device Manager", version="1.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


def device_or_404(device_id):
    d = query("SELECT * FROM devices WHERE id=%s", (device_id,), one=True)
    if not d:
        raise HTTPException(404, "device not found")
    return d


# ---- fleet ---------------------------------------------------------------- #
@app.get("/api/health")
def health():
    return {"mqtt_connected": ingestor.client.is_connected(), "queue": ingestor.q.qsize(), **ingestor.stats}


@app.get("/api/types")
def types():
    return DEVICE_TYPES


@app.get("/api/stats")
def stats():
    s = query("""SELECT count(*) AS total, count(*) FILTER (WHERE online) AS online,
                        count(*) FILTER (WHERE NOT online) AS offline FROM devices""", one=True)
    by_type = {r["type"]: r["n"] for r in query("SELECT type, count(*) n FROM devices GROUP BY type")}
    a = query("""SELECT count(*) FILTER (WHERE severity='critical') AS critical,
                        count(*) FILTER (WHERE severity='warning') AS warning
                 FROM alerts WHERE resolved_at IS NULL""", one=True)
    rate = query("SELECT count(*) n FROM telemetry WHERE ts > now() - interval '60 seconds'", one=True)
    return {**s, "by_type": by_type, "alerts": a, "msgs_per_min": rate["n"],
            "mqtt_connected": ingestor.client.is_connected()}


@app.get("/api/devices")
def list_devices(type: str | None = None, online: bool | None = None, q: str | None = None):
    sql, args = "SELECT * FROM devices WHERE TRUE", []
    if type:
        sql += " AND type=%s"; args.append(type)
    if online is not None:
        sql += " AND online=%s"; args.append(online)
    if q:
        sql += " AND (name ILIKE %s OR id ILIKE %s)"; args += [f"%{q}%"] * 2
    devices = query(sql + " ORDER BY name", args)
    counts = {r["device_id"]: r for r in query(
        """SELECT device_id, count(*) n, max(CASE severity WHEN 'critical' THEN 2 ELSE 1 END) sev
           FROM alerts WHERE resolved_at IS NULL GROUP BY device_id""")}
    for d in devices:
        c = counts.get(d["id"])
        d["active_alerts"] = c["n"] if c else 0
        d["alert_level"] = {2: "critical", 1: "warning"}.get(c["sev"]) if c else None
    return devices


@app.get("/api/devices/{device_id}")
def get_device(device_id: str):
    return device_or_404(device_id)


@app.post("/api/devices", status_code=202)
def provision(body: NewDevice):
    """Ask the simulator to spawn a new virtual device. It registers itself over MQTT."""
    if body.type not in DEVICE_TYPES:
        raise HTTPException(400, f"type must be one of {list(DEVICE_TYPES)}")
    device_id = f"{SHORT[body.type]}-{uuid.uuid4().hex[:6]}"
    ingestor.publish("sim/create", {"id": device_id, "type": body.type, "name": body.name})
    add_event(device_id, "info", f"Provisioning requested: {body.name}")
    return {"id": device_id, "status": "provisioning"}


@app.delete("/api/devices/{device_id}", status_code=202)
def decommission(device_id: str):
    device_or_404(device_id)
    ingestor.publish("sim/delete", {"id": device_id})
    ingestor.publish(f"devices/{device_id}/status", b"", retain=True)  # clear retained registration
    add_event(device_id, "warning", "Decommissioned")
    return {"id": device_id, "status": "decommissioning"}


# ---- telemetry ------------------------------------------------------------ #
@app.get("/api/devices/{device_id}/telemetry")
def telemetry(device_id: str, minutes: float = Query(15, gt=0, le=1440), limit: int = Query(500, le=5000)):
    rows = query("""SELECT data FROM telemetry WHERE device_id=%s AND ts > now() - make_interval(secs => %s)
                    ORDER BY ts DESC LIMIT %s""", (device_id, minutes * 60, limit))
    return [r["data"] for r in reversed(rows)]


@app.get("/api/devices/{device_id}/rejected")
def rejected(device_id: str, limit: int = 20):
    return query("SELECT * FROM rejected_messages WHERE device_id=%s ORDER BY received_at DESC LIMIT %s",
                 (device_id, limit))


# ---- commands ------------------------------------------------------------- #
@app.post("/api/devices/{device_id}/commands", status_code=202)
def send_command(device_id: str, body: CommandIn):
    d = device_or_404(device_id)
    allowed = {c["name"] for c in DEVICE_TYPES.get(d["type"], {}).get("commands", [])}
    if body.command not in allowed:
        raise HTTPException(400, f"'{body.command}' is not supported by {d['type']}")
    if not d["online"]:
        raise HTTPException(409, "device is offline")
    cmd_id = uuid.uuid4().hex[:12]
    row = query("""INSERT INTO commands(cmd_id, device_id, command, params, status)
                   VALUES (%s,%s,%s,%s,'sent') RETURNING *""",
                (cmd_id, device_id, body.command, Jsonb(body.params)), one=True)
    ingestor.publish(f"devices/{device_id}/cmd", {"cmd_id": cmd_id, "command": body.command, "params": body.params})
    hub.broadcast("command", row)
    return row


@app.get("/api/devices/{device_id}/commands")
def command_history(device_id: str, limit: int = 20):
    return query("SELECT * FROM commands WHERE device_id=%s ORDER BY sent_at DESC LIMIT %s", (device_id, limit))


# ---- alerts & events ------------------------------------------------------ #
@app.get("/api/alerts")
def list_alerts(active: bool = True, device_id: str | None = None, limit: int = 100):
    sql = """SELECT a.*, d.name AS device_name, d.type AS device_type
             FROM alerts a LEFT JOIN devices d ON d.id = a.device_id WHERE TRUE"""
    args = []
    if active:
        sql += " AND a.resolved_at IS NULL"
    if device_id:
        sql += " AND a.device_id=%s"; args.append(device_id)
    return query(sql + " ORDER BY a.started_at DESC LIMIT %s", args + [limit])


@app.post("/api/alerts/{alert_id}/ack")
def ack_alert(alert_id: int):
    row = query("UPDATE alerts SET acknowledged=TRUE WHERE id=%s RETURNING *", (alert_id,), one=True)
    if not row:
        raise HTTPException(404, "alert not found")
    hub.broadcast("alert", row)
    return row


@app.get("/api/events")
def events(limit: int = 50, device_id: str | None = None):
    if device_id:
        return query("SELECT * FROM events WHERE device_id=%s ORDER BY id DESC LIMIT %s", (device_id, limit))
    return query("SELECT * FROM events ORDER BY id DESC LIMIT %s", (limit,))


# ---- live feed ------------------------------------------------------------ #
@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    hub.clients.add(ws)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        hub.clients.discard(ws)


# ---- serve the built React app (production) -------------------------------- #
if FRONTEND_DIR.exists():
    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        f = FRONTEND_DIR / path
        if path and f.is_file() and FRONTEND_DIR in f.resolve().parents:
            return FileResponse(f)
        return FileResponse(FRONTEND_DIR / "index.html")
