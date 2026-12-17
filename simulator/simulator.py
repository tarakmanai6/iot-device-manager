"""
Virtual IoT device simulator.

Each virtual device has its own MQTT connection, with its own Last-Will
message, so the broker announces it "offline" if it dies or loses the network.

Topics (prefix = iot):
  iot/devices/<id>/status     retained  {"online", "type", "name", "fw", "interval", "ts"}
  iot/devices/<id>/telemetry            {"ts", "seq", ...metrics}
  iot/devices/<id>/heartbeat            {"ts", "seq", "state"}            (industrial controllers)
  iot/devices/<id>/cmd                  {"cmd_id", "command", "params"}   (inbound)
  iot/devices/<id>/ack                  {"cmd_id", "command", "ok", "message", "ts"}
  iot/sim/create                        {"id", "type", "name"}  (inbound, shared subscription:
                                         with several simulator processes, exactly one spawns it)
  iot/sim/delete                        {"id"}                  (inbound, every process; the owner acts)

Failure modes (random with --failure-rate, or on demand with the inject_fault command):
  network  - connection silently drops (broker fires the Last-Will after keep-alive expires)
  stuck    - sensor keeps reporting the same frozen value
  spike    - out-of-range readings (backend validation should flag them)
  malformed- broken / incomplete payloads (backend validation should reject them)
  fault    - industrial controller trips into FAULT state with an error code

Usage:
  python simulator.py                         # default fleet (or the saved one)
  python simulator.py --count 200             # spawn 200 devices with a realistic mix
  python simulator.py --failure-rate 0.002    # random failures per device per tick
"""
import argparse
import json
import logging
import math
import os
import random
import signal
import socket
import threading
import time
import uuid
import zlib

import paho.mqtt.client as mqtt

BROKER_HOST = os.getenv("MQTT_HOST", "localhost")
BROKER_PORT = int(os.getenv("MQTT_PORT", "1883"))
PREFIX = os.getenv("MQTT_PREFIX", "iot")
STATE_FILE = os.getenv("SIM_STATE_FILE", "devices.json")
FIRMWARE = "2.0.1"
KEEPALIVE = 10
FAILURE_MODES = ("network", "stuck", "spike", "malformed")

logging.basicConfig(level=logging.INFO, format="%(asctime)s [sim] %(message)s")
log = logging.getLogger("sim")
failure_rate = 0.0  # set from CLI


def now() -> float:
    return round(time.time(), 3)


# --------------------------------------------------------------------------- #
# Base device
# --------------------------------------------------------------------------- #
class VirtualDevice:
    TYPE = "generic"
    DEFAULT_INTERVAL = 5.0

    def __init__(self, device_id: str, name: str, interval: float | None = None):
        self.id = device_id
        self.name = name
        self.interval = interval or self.DEFAULT_INTERVAL
        self.started = time.time()
        self.seq = 0
        self.fault: str | None = None   # active failure mode
        self.fault_until = 0.0
        self.frozen: dict | None = None
        self.rebooting = False
        self._stop = threading.Event()
        self._t = random.random() * 1000  # phase offset so devices don't look identical
        self.base = f"{PREFIX}/devices/{device_id}"
        self._new_client()

    # ---- MQTT plumbing ---------------------------------------------------- #
    def _new_client(self):
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                  client_id=f"sim-{self.id}", clean_session=True)
        self.client.will_set(f"{self.base}/status", self._status_payload(False), qos=1, retain=True)
        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message
        self.client.reconnect_delay_set(1, 15)

    def _status_payload(self, online: bool) -> str:
        return json.dumps({"online": online, "type": self.TYPE, "name": self.name,
                           "fw": FIRMWARE, "interval": self.interval, "ts": now()})

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            return
        client.subscribe(f"{self.base}/cmd", qos=1)
        self.publish_status(True)
        log.info("%s (%s) online", self.id, self.TYPE)

    def _on_message(self, client, userdata, msg):
        try:
            data = json.loads(msg.payload)
            command, params, cmd_id = data.get("command"), data.get("params") or {}, data.get("cmd_id")
        except (ValueError, AttributeError):
            return
        try:
            ok, message = self.handle_command(command, params)
        except Exception as exc:  # never let a bad command kill the device
            ok, message = False, f"error: {exc}"
        client.publish(f"{self.base}/ack", json.dumps(
            {"cmd_id": cmd_id, "command": command, "ok": ok, "message": message, "ts": now()}), qos=1)
        log.info("%s <- %s %s => %s", self.id, command, params, message)

    def publish(self, kind: str, payload, qos=0):
        body = payload if isinstance(payload, (str, bytes)) else json.dumps(payload)
        self.client.publish(f"{self.base}/{kind}", body, qos=qos)

    def publish_status(self, online: bool):
        self.client.publish(f"{self.base}/status", self._status_payload(online), qos=1, retain=True)

    def start(self):
        self.client.connect_async(BROKER_HOST, BROKER_PORT, keepalive=KEEPALIVE)
        self.client.loop_start()
        threading.Thread(target=self._run, daemon=True, name=f"dev-{self.id}").start()

    def stop(self, remove: bool = False):
        self._stop.set()
        try:
            if remove:  # empty retained message = device gone for good
                self.client.publish(f"{self.base}/status", b"", qos=1, retain=True).wait_for_publish(2)
            else:
                self.publish_status(False)
            time.sleep(0.2)
            self.client.disconnect()
        finally:
            self.client.loop_stop()

    # ---- main loop -------------------------------------------------------- #
    def _run(self):
        next_tick = time.time()
        while not self._stop.is_set():
            self._maybe_fail()
            self._maybe_recover()
            if time.time() >= next_tick:
                next_tick = time.time() + self.interval
                if self.client.is_connected() and not self.rebooting and self.fault != "network":
                    self._t += self.interval
                    self.seq += 1
                    self._send_telemetry()
            self.on_tick()
            self._stop.wait(0.5)

    def on_tick(self):
        """Called every 0.5 s (heartbeats etc.)."""

    def _send_telemetry(self):
        if self.fault == "malformed":
            self.publish("telemetry", random.choice([
                "{not json", json.dumps({"seq": self.seq}),                     # missing ts / metrics
                json.dumps({"ts": "yesterday", "seq": self.seq, **self.read()}),  # wrong types
            ]))
            return
        reading = self.read()
        if self.fault == "stuck":
            self.frozen = self.frozen or reading
            reading = self.frozen
        elif self.fault == "spike":
            reading = self.spike(reading)
        self.publish("telemetry", {"ts": now(), "seq": self.seq,
                                   "uptime": int(time.time() - self.started),
                                   "rssi": random.randint(-85, -40), **reading})

    # ---- failures --------------------------------------------------------- #
    def _maybe_fail(self):
        if self.fault or failure_rate <= 0:
            return
        if random.random() < failure_rate / 2:  # loop runs twice per second
            self.inject(random.choice(self.failure_modes()), random.uniform(20, 90))

    def failure_modes(self):
        return FAILURE_MODES

    def inject(self, mode: str, duration: float = 60):
        self.fault, self.fault_until, self.frozen = mode, time.time() + duration, None
        log.warning("%s FAULT %s for %.0fs", self.id, mode, duration)
        if mode == "network":
            # Stop the network loop without a clean DISCONNECT -> broker sends the Last-Will
            self.client.loop_stop()
            try:
                self.client.socket().close()
            except Exception:
                pass

    def clear_fault(self):
        mode, self.fault, self.frozen = self.fault, None, None
        if mode == "network":
            self._new_client()
            self.client.connect_async(BROKER_HOST, BROKER_PORT, keepalive=KEEPALIVE)
            self.client.loop_start()
        log.info("%s recovered from %s", self.id, mode)

    def _maybe_recover(self):
        if self.fault and self.fault_until and time.time() > self.fault_until:
            self.clear_fault()

    # ---- behaviour to override -------------------------------------------- #
    def read(self) -> dict:
        return {}

    def spike(self, reading: dict) -> dict:
        return reading

    def handle_command(self, command: str, params: dict):
        if command == "ping":
            return True, "pong"
        if command == "set_interval":
            try:
                value = float(params.get("seconds"))
            except (TypeError, ValueError):
                return False, "seconds must be a number"
            if not 1 <= value <= 3600:
                return False, "seconds must be between 1 and 3600"
            self.interval = value
            self.publish_status(True)
            return True, f"interval set to {value:g}s"
        if command == "reboot":
            threading.Thread(target=self._reboot, daemon=True).start()
            return True, "rebooting"
        if command == "inject_fault":
            mode = params.get("mode", "spike")
            if mode not in self.failure_modes():
                return False, f"mode must be one of {list(self.failure_modes())}"
            duration = float(params.get("seconds", 60))
            # delay so the ack goes out before a network fault cuts the link
            threading.Timer(0.3, self.inject, args=(mode, duration)).start()
            return True, f"injecting '{mode}' for {duration:g}s"
        if command == "clear_fault":
            if not self.fault:
                return True, "no active fault"
            self.clear_fault()
            return True, "fault cleared"
        return self.handle_specific(command, params)

    def handle_specific(self, command, params):
        return False, f"unknown command '{command}'"

    def _reboot(self):
        self.rebooting = True
        self.publish_status(False)
        time.sleep(3)
        self.started, self.fault, self.frozen = time.time(), None, None
        self.rebooting = False
        self.publish_status(True)

    def to_dict(self):
        return {"id": self.id, "type": self.TYPE, "name": self.name, "interval": self.interval}


# --------------------------------------------------------------------------- #
# Device models
# --------------------------------------------------------------------------- #
class TemperatureSensor(VirtualDevice):
    """Battery-powered sensor sending periodic temperature/humidity readings."""
    TYPE = "temperature_sensor"
    DEFAULT_INTERVAL = 5.0

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.offset = 0.0
        self.base_temp = random.uniform(18, 25)
        self.battery = random.uniform(60, 100)

    def read(self):
        self.battery = max(0.0, self.battery - random.uniform(0.005, 0.03))
        temp = self.base_temp + 3 * math.sin(self._t / 300) + random.gauss(0, 0.15) + self.offset
        hum = 45 + 10 * math.cos(self._t / 400) + random.gauss(0, 0.8)
        return {"temperature": round(temp, 2), "humidity": round(min(max(hum, 0), 100), 1),
                "battery": round(self.battery, 1)}

    def spike(self, r):
        return {**r, "temperature": random.choice([-75.0, 148.5, 999.0])}

    def handle_specific(self, command, params):
        if command == "calibrate":
            try:
                self.offset = float(params.get("offset", 0))
            except (TypeError, ValueError):
                return False, "offset must be a number"
            return True, f"calibration offset {self.offset:+.2f} °C"
        if command == "replace_battery":
            self.battery = 100.0
            return True, "battery replaced"
        return super().handle_specific(command, params)


class SmartMeter(VirtualDevice):
    """Mains-powered energy meter with a daily-ish load profile."""
    TYPE = "smart_meter"
    DEFAULT_INTERVAL = 5.0

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.base_load = random.uniform(0.5, 8.0)   # kW
        self.energy_kwh = random.uniform(1000, 50000)
        self.relay_closed = True

    def read(self):
        if self.relay_closed:
            profile = 1 + 0.6 * math.sin(self._t / 600) + 0.2 * math.sin(self._t / 37)
            power = max(0.05, self.base_load * profile * random.uniform(0.95, 1.05))
        else:
            power = 0.0
        voltage = random.gauss(230, 1.8)
        self.energy_kwh += power * self.interval / 3600
        return {"power_kw": round(power, 3), "voltage": round(voltage, 1),
                "current": round(power * 1000 / voltage, 2), "frequency": round(random.gauss(50, 0.02), 3),
                "energy_kwh": round(self.energy_kwh, 3), "relay_closed": self.relay_closed}

    def spike(self, r):
        return {**r, "voltage": random.choice([0.0, 412.0]), "power_kw": 250.0}

    def handle_specific(self, command, params):
        if command in ("connect", "disconnect"):
            self.relay_closed = command == "connect"
            return True, "supply connected" if self.relay_closed else "supply disconnected"
        return super().handle_specific(command, params)


class IndustrialController(VirtualDevice):
    """PLC-style motor controller: accepts commands, sends heartbeats, can trip to FAULT."""
    TYPE = "industrial_controller"
    DEFAULT_INTERVAL = 3.0
    HEARTBEAT = 2.0
    ERROR_CODES = {"E101": "motor overtemperature", "E202": "overcurrent",
                   "E303": "pressure out of range", "E404": "encoder lost"}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.state = "RUNNING"
        self.setpoint = random.choice([900, 1200, 1500])
        self.speed = float(self.setpoint)
        self.motor_temp = random.uniform(40, 55)
        self.error_code = None
        self.hb_seq = 0
        self._next_hb = 0.0

    def failure_modes(self):
        return FAILURE_MODES + ("fault",)

    def inject(self, mode, duration=60):
        if mode == "fault":
            self.trip(random.choice(list(self.ERROR_CODES)))
            return  # stays in FAULT until reset_fault
        super().inject(mode, duration)

    def trip(self, code):
        self.state, self.error_code = "FAULT", code
        log.warning("%s tripped: %s %s", self.id, code, self.ERROR_CODES[code])

    def on_tick(self):
        if time.time() >= self._next_hb and self.client.is_connected() \
                and self.fault != "network" and not self.rebooting:
            self._next_hb = time.time() + self.HEARTBEAT
            self.hb_seq += 1
            self.publish("heartbeat", {"ts": now(), "seq": self.hb_seq, "state": self.state})

    def read(self):
        target = self.setpoint if self.state == "RUNNING" else 0
        self.speed += (target - self.speed) * 0.3 + random.gauss(0, 3)
        self.speed = max(0.0, self.speed)
        heat = 55 + self.speed / 100 if self.state == "RUNNING" else 30
        self.motor_temp += (heat - self.motor_temp) * 0.1 + random.gauss(0, 0.2)
        if self.state == "RUNNING" and self.motor_temp > 95:
            self.trip("E101")
        return {"state": self.state, "speed_rpm": round(self.speed), "setpoint_rpm": self.setpoint,
                "motor_temp": round(self.motor_temp, 1),
                "pressure_bar": round(random.gauss(6.0 if self.state == "RUNNING" else 1.0, 0.1), 2),
                "error_code": self.error_code}

    def spike(self, r):
        return {**r, "motor_temp": 180.0, "pressure_bar": -4.0}

    def handle_specific(self, command, params):
        if command == "start":
            if self.state == "FAULT":
                return False, f"in FAULT ({self.error_code}); reset_fault first"
            self.state = "RUNNING"
            return True, "motor started"
        if command == "stop":
            if self.state == "FAULT":
                return False, "already stopped (FAULT)"
            self.state = "STOPPED"
            return True, "motor stopped"
        if command == "set_speed":
            try:
                rpm = int(float(params.get("rpm")))
            except (TypeError, ValueError):
                return False, "rpm must be a number"
            if not 0 <= rpm <= 3000:
                return False, "rpm must be between 0 and 3000"
            self.setpoint = rpm
            return True, f"setpoint {rpm} rpm"
        if command == "reset_fault":
            if self.state != "FAULT":
                return True, "no fault to reset"
            self.state, self.error_code, self.motor_temp = "STOPPED", None, 50.0
            return True, "fault reset, controller STOPPED"
        return super().handle_specific(command, params)


DEVICE_TYPES = {cls.TYPE: cls for cls in (TemperatureSensor, SmartMeter, IndustrialController)}
SHORT = {"temperature_sensor": "temp", "smart_meter": "meter", "industrial_controller": "plc"}

DEFAULT_FLEET = [
    ("temperature_sensor", "Office temperature"),
    ("temperature_sensor", "Warehouse temperature"),
    ("temperature_sensor", "Cold room"),
    ("smart_meter", "Main building meter"),
    ("smart_meter", "Workshop meter"),
    ("industrial_controller", "Conveyor line A"),
    ("industrial_controller", "Pump station 1"),
]
SITES = ["Lyon", "Paris", "Lagos", "Lille", "Nantes", "Toulouse"]


# --------------------------------------------------------------------------- #
# Fleet manager
# --------------------------------------------------------------------------- #
class Fleet:
    def __init__(self, count: int | None):
        self.count = count
        self.devices: dict[str, VirtualDevice] = {}
        self.lock = threading.Lock()
        self.control = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                   client_id=f"sim-control-{uuid.uuid4().hex[:6]}")
        self.control.on_connect = lambda c, u, f, rc, p: c.subscribe(
            [(f"$share/simulators/{PREFIX}/sim/create", 1), (f"{PREFIX}/sim/delete", 1)])
        self.control.on_message = self._on_control
        self.control.reconnect_delay_set(1, 10)

    def _generated_fleet(self, n):
        mix = ["temperature_sensor"] * 5 + ["smart_meter"] * 3 + ["industrial_controller"] * 2
        # per-process tag so several simulator processes (docker compose --scale) never reuse an ID
        tag = os.getenv("SIM_INSTANCE") or format(zlib.crc32(socket.gethostname().encode()) & 0xFFFF, "04x")
        out = []
        for i in range(n):
            t = mix[i % len(mix)]
            label = {"temperature_sensor": "Temp", "smart_meter": "Meter", "industrial_controller": "Line"}[t]
            out.append({"id": f"{SHORT[t]}-{tag}-{i + 1:03d}", "type": t,
                        "name": f"{random.choice(SITES)} {label} {i + 1}"})
        return out

    def load(self):
        entries = []
        if self.count:
            entries = self._generated_fleet(self.count)
        elif os.path.exists(STATE_FILE):
            try:
                with open(STATE_FILE) as f:
                    entries = json.load(f)
            except (OSError, ValueError):
                log.warning("could not read %s, using default fleet", STATE_FILE)
        if not entries:
            entries = [{"id": f"{SHORT[t]}-{i + 1:02d}", "type": t, "name": n}
                       for i, (t, n) in enumerate(DEFAULT_FLEET)]
        for e in entries:
            self.create(e["type"], e.get("name"), e["id"], e.get("interval"), save=False)
            time.sleep(0.01)  # don't hammer the broker with hundreds of simultaneous connects
        self.save()

    def save(self):
        try:
            with open(STATE_FILE, "w") as f:
                json.dump([d.to_dict() for d in self.devices.values()], f, indent=2)
        except OSError:
            log.warning("could not save %s", STATE_FILE)

    def create(self, dtype, name=None, device_id=None, interval=None, save=True):
        cls = DEVICE_TYPES.get(dtype)
        if not cls:
            log.warning("unknown device type %s", dtype)
            return None
        device_id = device_id or f"{SHORT[dtype]}-{uuid.uuid4().hex[:6]}"
        with self.lock:
            if device_id in self.devices:
                return self.devices[device_id]
            dev = cls(device_id, name or device_id, interval)
            self.devices[device_id] = dev
        dev.start()
        if save:
            self.save()
        return dev

    def delete(self, device_id):
        with self.lock:
            dev = self.devices.pop(device_id, None)
        if dev:
            dev.stop(remove=True)
            self.save()
            log.info("%s removed", device_id)

    def _on_control(self, client, userdata, msg):
        try:
            data = json.loads(msg.payload)
        except ValueError:
            return
        if msg.topic.endswith("/create"):
            threading.Thread(target=self.create, args=(data.get("type"), data.get("name"), data.get("id")),
                             daemon=True).start()
        elif msg.topic.endswith("/delete"):
            threading.Thread(target=self.delete, args=(data.get("id"),), daemon=True).start()

    def run(self):
        self.control.connect_async(BROKER_HOST, BROKER_PORT, keepalive=30)
        self.control.loop_start()
        self.load()
        log.info("simulating %d devices against %s:%s (failure rate %s)",
                 len(self.devices), BROKER_HOST, BROKER_PORT, failure_rate)
        stop = threading.Event()
        signal.signal(signal.SIGINT, lambda *_: stop.set())
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
        stop.wait()
        log.info("shutting down")
        threads = [threading.Thread(target=dev.stop) for dev in self.devices.values()]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)
        self.control.loop_stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Virtual IoT device fleet")
    parser.add_argument("--count", type=int, default=int(os.getenv("SIM_COUNT", "0")) or None,
                        help="generate N devices instead of loading the saved fleet")
    parser.add_argument("--failure-rate", type=float, default=float(os.getenv("SIM_FAILURE_RATE", "0.001")),
                        help="probability per device per second of a random failure (0 = never)")
    args = parser.parse_args()
    failure_rate = args.failure_rate
    Fleet(args.count).run()
