"""
The adapter: connects the IEC 104 side with MQTT and the REST API (FastAPI).

    IEC 104 value   -> JSON -> MQTT + latest values (GET /points)
    JSON command    -> IEC 104 command -> JSON result (MQTT or POST /commands)
    demo screen     -> GET /  (reads /points, /health, /events)
"""
import logging
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from . import codec
from .config import load_settings
from .events import EventLog, describe_frame, kind_of
from .iec104 import CommandError, Iec104
from .mqtt import Mqtt

SCREEN = Path(__file__).parent / "static" / "index.html"

log = logging.getLogger("adapter")


class CommandRequest(BaseModel):
    device: str
    ca: int
    ioa: int
    value: bool | int | float | str
    requestId: str | None = None


def create_app(config_path: str) -> FastAPI:
    settings = load_settings(config_path)
    latest: dict[tuple, dict] = {}      # last value of every point
    status: dict[str, dict] = {}        # connection status of every device
    events = EventLog()                 # what happened, for the demo screen
    mqtt: Mqtt | None = None

    # ---------------------------------------------------- IEC 104 -> JSON
    def on_value(msg: dict) -> None:
        latest[(msg["device"], msg["ca"], msg["ioa"])] = msg
        if mqtt:
            mqtt.publish_value(msg)
        name = msg["name"] or f"IOA {msg['ioa']}"
        value = {"ON": "ON (closed)", "OFF": "OFF (open)"}.get(msg["value"], msg["value"])             if msg["type"].startswith("M_DP") else msg["value"]
        events.add("Adapter", "MQTT / API" if mqtt else "API",
                   f"JSON {name} = {value} {msg['unit'] or ''} ({msg['quality']}, {msg['reason']})",
                   kind_of(msg["type"]))

    def on_status(msg: dict) -> None:
        status[msg["device"]] = msg
        if mqtt:
            mqtt.publish_status(msg)
        events.add("Adapter", "RTU", f"connection {msg['state']}", "system")

    def on_frame(device: str, direction: str, frame: dict) -> None:
        source, target = ("Adapter", "RTU") if direction == "out" else ("RTU", "Adapter")
        events.add(source, target, "IEC 104 " + describe_frame(frame), kind_of(frame["type"].name))

    # ---------------------------------------------------- JSON -> IEC 104
    def run_command(device: str, ca: int, ioa: int, value, request_id: str | None = None, source: str = "API") -> dict:
        events.add(source, "Adapter", f"JSON command {device}/{ca}/{ioa} = {value}", "command")
        try:
            result = iec.send_command(device, ca, ioa, value)
        except CommandError as e:
            result = {"device": device, "ca": ca, "ioa": ioa, "value": value,
                      "status": "rejected", "error": str(e), "time": codec.now()}
        result["requestId"] = request_id
        log.info("command %s/%s/%s = %s -> %s %s", device, ca, ioa, value, result["status"], result["error"] or "")
        if mqtt:
            mqtt.publish_result(result)
        ok = result["status"] == "confirmed"
        events.add("Adapter", source, f"JSON result: {result['status'].upper()}"
                   + (f" in {result['durationMs']} ms" if ok else f" ({result['error']})"),
                   "ok" if ok else "error")
        return result

    def on_mqtt_command(device: str, ca: int, ioa: int, payload: dict) -> None:
        # run in a thread: waiting for the device must not block MQTT
        threading.Thread(target=run_command, daemon=True,
                         args=(device, ca, ioa, payload.get("value"), payload.get("requestId"), "MQTT")).start()

    iec = Iec104(settings, on_value, on_status, on_frame)
    if settings.mqtt.get("enabled", True):
        mqtt = Mqtt(settings.mqtt, on_mqtt_command)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        iec.start()
        yield
        iec.stop()
        if mqtt:
            mqtt.close()

    app = FastAPI(title="IEC 104 Adapter", lifespan=lifespan)
    app.state.settings = settings

    # ---------------------------------------------------- REST API
    @app.get("/", include_in_schema=False)
    def screen():
        return FileResponse(SCREEN)

    @app.get("/events")
    def get_events(after: int = 0):
        return events.after(after)

    @app.get("/health")
    def health():
        return {"devices": status, "points": len(latest)}

    @app.get("/points")
    def get_points(device: str | None = None):
        return [v for k, v in sorted(latest.items()) if device in (None, k[0])]

    @app.get("/points/{device}/{ca}/{ioa}")
    def get_point(device: str, ca: int, ioa: int):
        if (device, ca, ioa) not in latest:
            raise HTTPException(404, "no value for this point yet")
        return latest[(device, ca, ioa)]

    @app.post("/devices/{device}/interrogation")
    def interrogation(device: str):
        try:
            return {"device": device, "status": "done" if iec.interrogation(device) else "failed"}
        except CommandError as e:
            raise HTTPException(409, str(e))

    @app.post("/commands")
    def send_command(cmd: CommandRequest):
        result = run_command(cmd.device, cmd.ca, cmd.ioa, cmd.value, cmd.requestId, "Control room")
        code = {"confirmed": 200, "rejected": 400}.get(result["status"], 502)
        return JSONResponse(result, status_code=code)

    return app
