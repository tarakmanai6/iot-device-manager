"""
Telemetry validation + device catalogue.

Every inbound telemetry message is validated against the model for its device
type. Ranges are *physical plausibility* limits: a reading outside them is a
broken sensor or corrupt payload, not a real value, so it is rejected (and an
alert is raised) instead of being stored as history.
"""
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class BaseTelemetry(BaseModel):
    model_config = ConfigDict(extra="allow")
    ts: float = Field(gt=1_600_000_000)          # unix seconds
    seq: int = Field(ge=0)
    uptime: Optional[int] = Field(default=None, ge=0)
    rssi: Optional[int] = Field(default=None, ge=-120, le=0)


class TemperatureTelemetry(BaseTelemetry):
    temperature: float = Field(ge=-40, le=85)
    humidity: float = Field(ge=0, le=100)
    battery: float = Field(ge=0, le=100)


class MeterTelemetry(BaseTelemetry):
    power_kw: float = Field(ge=0, le=100)
    voltage: float = Field(ge=150, le=300)
    current: float = Field(ge=0, le=500)
    frequency: float = Field(ge=45, le=55)
    energy_kwh: float = Field(ge=0)
    relay_closed: bool


class ControllerTelemetry(BaseTelemetry):
    state: Literal["RUNNING", "STOPPED", "FAULT"]
    speed_rpm: float = Field(ge=0, le=3500)
    setpoint_rpm: float = Field(ge=0, le=3000)
    motor_temp: float = Field(ge=-20, le=150)
    pressure_bar: float = Field(ge=0, le=20)
    error_code: Optional[str] = None


class Heartbeat(BaseModel):
    ts: float
    seq: int
    state: Optional[str] = None


TELEMETRY_MODELS = {
    "temperature_sensor": TemperatureTelemetry,
    "smart_meter": MeterTelemetry,
    "industrial_controller": ControllerTelemetry,
}

COMMON_COMMANDS = [
    {"name": "ping", "params": []},
    {"name": "reboot", "params": []},
    {"name": "set_interval", "params": [{"name": "seconds", "type": "number", "default": 5}]},
    {"name": "inject_fault", "params": [{"name": "mode", "type": "select", "default": "spike",
                                          "options": ["network", "stuck", "spike", "malformed"]},
                                         {"name": "seconds", "type": "number", "default": 60}]},
    {"name": "clear_fault", "params": []},
]

DEVICE_TYPES = {
    "temperature_sensor": {
        "label": "Temperature sensor",
        "metrics": [{"key": "temperature", "unit": "°C"}, {"key": "humidity", "unit": "%"},
                    {"key": "battery", "unit": "%"}],
        "commands": COMMON_COMMANDS + [
            {"name": "calibrate", "params": [{"name": "offset", "type": "number", "default": 0}]},
            {"name": "replace_battery", "params": []}],
    },
    "smart_meter": {
        "label": "Smart meter",
        "metrics": [{"key": "power_kw", "unit": "kW"}, {"key": "voltage", "unit": "V"},
                    {"key": "current", "unit": "A"}, {"key": "energy_kwh", "unit": "kWh"}],
        "commands": COMMON_COMMANDS + [{"name": "connect", "params": []},
                                       {"name": "disconnect", "params": []}],
    },
    "industrial_controller": {
        "label": "Industrial controller",
        "metrics": [{"key": "speed_rpm", "unit": "rpm"}, {"key": "motor_temp", "unit": "°C"},
                    {"key": "pressure_bar", "unit": "bar"}],
        "commands": COMMON_COMMANDS + [
            {"name": "start", "params": []}, {"name": "stop", "params": []},
            {"name": "set_speed", "params": [{"name": "rpm", "type": "number", "default": 1200}]},
            {"name": "reset_fault", "params": []},
            {"name": "inject_fault", "params": [{"name": "mode", "type": "select", "default": "fault",
                                                  "options": ["fault", "network", "stuck", "spike", "malformed"]},
                                                 {"name": "seconds", "type": "number", "default": 60}]}],
    },
}
# industrial controller overrides the common inject_fault (adds "fault" mode): keep the last definition
for t in DEVICE_TYPES.values():
    seen = {}
    for c in t["commands"]:
        seen[c["name"]] = c
    t["commands"] = list(seen.values())


class NewDevice(BaseModel):
    type: str
    name: str = Field(min_length=1, max_length=80)


class CommandIn(BaseModel):
    command: str
    params: dict = {}
