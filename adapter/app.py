"""
The adapter service (FastAPI): IEC 104 on one side, JSON request/response on the other.

    IEC 104 value  -> JSON, kept as the latest value   GET  /points
    JSON command   -> IEC 104 command -> JSON result   POST /commands
    traffic trace (IEC 104 frames, JSON, commands)     GET  /events  + console log (docker logs)
"""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from . import codec
from .config import load_settings
from .events import EventLog, describe_frame, kind_of
from .iec104 import CommandError, Iec104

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
    events = EventLog(log_to_console=settings.log_traffic)

    # ---------------------------------------------------- IEC 104 -> JSON
    def on_value(msg: dict) -> None:
        latest[(msg["device"], msg["ca"], msg["ioa"])] = msg
        name = msg["name"] or f"IOA {msg['ioa']}"
        value = msg["value"]
        if msg["type"].startswith("M_DP"):
            value = {"ON": "ON (closed)", "OFF": "OFF (open)"}.get(value, value)
        events.add("Adapter", "API", f"JSON {name} = {value} {msg['unit'] or ''} ({msg['quality']}, {msg['reason']})",
                   kind_of(msg["type"]), msg["ioa"])

    def on_status(msg: dict) -> None:
        status[msg["device"]] = msg
        events.add("Adapter", "RTU", f"connection {msg['state']}", "system")

    def on_frame(device: str, direction: str, frame: dict) -> None:
        source, target = ("Adapter", "RTU") if direction == "out" else ("RTU", "Adapter")
        events.add(source, target, "IEC 104 " + describe_frame(frame), kind_of(frame["type"].name),
                   frame["firstInformationObjectAddress"], frame["raw"])

    iec = Iec104(settings, on_value, on_status, on_frame)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        iec.start()
        yield
        iec.stop()

    app = FastAPI(title="IEC 104 Adapter", lifespan=lifespan)
    app.state.settings = settings
    if settings.api.get("cors_origins"):            # allow browser apps (e.g. the demo screen) to call the API
        app.add_middleware(CORSMiddleware, allow_origins=settings.api["cors_origins"],
                           allow_methods=["*"], allow_headers=["*"])

    # ---------------------------------------------------- read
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

    @app.get("/events")
    def get_events(after: int = 0):
        return events.after(after)

    # ---------------------------------------------------- write (JSON -> IEC 104)
    @app.post("/devices/{device}/interrogation")
    def interrogation(device: str):
        try:
            return {"device": device, "status": "done" if iec.interrogation(device) else "failed"}
        except CommandError as e:
            raise HTTPException(409, str(e))

    @app.post("/commands")
    def send_command(cmd: CommandRequest):
        events.add("Client", "Adapter", f"JSON command {cmd.device}/{cmd.ca}/{cmd.ioa} = {cmd.value}", "command")
        try:
            result = iec.send_command(cmd.device, cmd.ca, cmd.ioa, cmd.value)
        except CommandError as e:
            result = {"device": cmd.device, "ca": cmd.ca, "ioa": cmd.ioa, "value": cmd.value,
                      "status": "rejected", "error": str(e), "time": codec.now()}
        result["requestId"] = cmd.requestId
        ok = result["status"] == "confirmed"
        events.add("Adapter", "Client", f"JSON result: {result['status'].upper()}"
                   + (f" in {result['durationMs']} ms" if ok else f" ({result['error']})"), "ok" if ok else "error")
        code = {"confirmed": 200, "rejected": 400}.get(result["status"], 502)
        return JSONResponse(result, status_code=code)

    return app
