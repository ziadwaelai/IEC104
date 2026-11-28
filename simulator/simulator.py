"""
Fake IEC 104 device (RTU) = a small substation, for testing and demos.

It is the IEC 104 SERVER (port 2404), station CA = 1:

  IOA  Type        Meaning                     Behaviour
  1001 M_ME_TF_1   Line 1 voltage (kV)         changes every 2 s
  1002 M_ME_TF_1   Line 1 current (A)          changes every 2 s (0 when the breaker is open)
  1003 M_ME_TE_1   Transformer temp (x0.1 C)   changes every 5 s
  1004 M_ME_NC_1   Power limit (MW)            set by command 5002
  2001 M_DP_TB_1   Breaker 1 position          set by command 5001 or locally
  3001 M_SP_TB_1   Fire alarm                  toggles now and then
  4001 M_IT_NA_1   Energy counter (kWh)        sent every 10 s (periodic)
  5001 C_DC_NA_1   Breaker 1 command           select-before-operate
  5002 C_SE_NC_1   Power limit set-point (MW)  direct

It also has a small HTTP API (port 8090) for the demo screen. It shows the device's
own state and lets you operate the breaker "locally", like a technician on site:
  GET  /state                 breaker, measurements, local mode
  POST /breaker   {"state": "OPEN" | "CLOSE"}
  POST /local-mode {"enabled": true | false}   (true = refuse remote commands)

Options: --port 2404, --ca 1, --api-port 8090 (0 = off), --api-host 127.0.0.1,
         --bad-quality (voltage sometimes INVALID), --refuse-commands
Run:  python simulator/simulator.py
"""
import argparse
import random
import sys
import threading
import time

import c104
import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel


class Substation:
    def __init__(self, port: int, ca: int, refuse_commands: bool):
        self.local_mode = refuse_commands     # True = remote commands are refused
        self.server = c104.Server(ip="0.0.0.0", port=port)
        station = self.server.add_station(common_address=ca)

        # monitoring points (device -> adapter)
        self.voltage = station.add_point(io_address=1001, type=c104.Type.M_ME_TF_1)
        self.current = station.add_point(io_address=1002, type=c104.Type.M_ME_TF_1)
        self.temperature = station.add_point(io_address=1003, type=c104.Type.M_ME_TE_1)
        self.power_limit = station.add_point(io_address=1004, type=c104.Type.M_ME_NC_1)
        self.breaker = station.add_point(io_address=2001, type=c104.Type.M_DP_TB_1)
        self.alarm = station.add_point(io_address=3001, type=c104.Type.M_SP_TB_1)
        self.energy = station.add_point(io_address=4001, type=c104.Type.M_IT_NA_1, report_ms=10_000)

        self.voltage.value = 132.0
        self.current.value = 400.0
        self.temperature.value = c104.Int16(450)      # 45.0 C (scale 0.1)
        self.power_limit.value = 50.0
        self.breaker.value = c104.Double.ON           # ON = closed
        self.alarm.value = False
        self.energy.value = 100_000

        # command points (adapter -> device); related point is sent back after the command
        breaker_cmd = station.add_point(io_address=5001, type=c104.Type.C_DC_NA_1, related_io_address=2001,
                                        related_io_autoreturn=True, command_mode=c104.CommandMode.SELECT_AND_EXECUTE)
        limit_cmd = station.add_point(io_address=5002, type=c104.Type.C_SE_NC_1, related_io_address=1004,
                                      related_io_autoreturn=True)
        breaker_cmd.on_receive(callable=self._on_breaker_command)
        limit_cmd.on_receive(callable=self._on_limit_command)
        self.server.on_connect(callable=self._on_connect)

    # ---------------------------------------------------- IEC 104 callbacks
    def _on_connect(self, server: c104.Server, ip: str) -> bool:
        print(f"[sim] client connected from {ip}")
        return True

    def _on_breaker_command(self, point: c104.Point, previous_info: c104.Information, message: c104.IncomingMessage) -> c104.ResponseState:
        if self.local_mode:
            print("[sim] breaker command REFUSED (local mode)")
            return c104.ResponseState.FAILURE
        if message.is_select_command:
            print("[sim] breaker SELECTED")
            return c104.ResponseState.SUCCESS
        print(f"[sim] breaker EXECUTE -> {point.value.name}")
        self.breaker.value = point.value
        return c104.ResponseState.SUCCESS

    def _on_limit_command(self, point: c104.Point, previous_info: c104.Information, message: c104.IncomingMessage) -> c104.ResponseState:
        if self.local_mode:
            print("[sim] set-point REFUSED (local mode)")
            return c104.ResponseState.FAILURE
        print(f"[sim] power limit -> {point.value}")
        self.power_limit.value = float(point.value)
        return c104.ResponseState.SUCCESS

    # ---------------------------------------------------- local operation (demo API)
    def operate_locally(self, close: bool) -> None:
        self.breaker.value = c104.Double.ON if close else c104.Double.OFF
        print(f"[sim] breaker operated LOCALLY -> {'CLOSED' if close else 'OPEN'}")
        self.breaker.transmit(cause=c104.Cot.RETURN_INFO_LOCAL)   # tell the control room

    def state(self) -> dict:
        return {
            "breaker": "CLOSED" if self.breaker.value == c104.Double.ON else "OPEN",
            "voltage": round(float(self.voltage.value), 2),
            "current": round(float(self.current.value), 1),
            "temperature": int(self.temperature.value) / 10,
            "powerLimit": float(self.power_limit.value),
            "alarm": bool(self.alarm.value),
            "energy": int(self.energy.value),
            "localMode": self.local_mode,
            "clientConnected": self.server.has_active_connections,
        }

    # ---------------------------------------------------- changing values
    def tick(self, n: int, bad_quality: bool) -> None:
        if n % 2 == 0:
            quality = c104.Quality.Invalid if bad_quality and random.random() < 0.2 else c104.Quality()
            self.voltage.info = c104.ShortInfo(actual=round(132.0 + random.uniform(-2.5, 2.5), 2), quality=quality)
            self.voltage.transmit(cause=c104.Cot.SPONTANEOUS)
            closed = self.breaker.value == c104.Double.ON
            self.current.value = round(400.0 + random.uniform(-30, 30), 1) if closed else 0.0
            self.current.transmit(cause=c104.Cot.SPONTANEOUS)
        if n % 5 == 0:
            self.temperature.value = c104.Int16(450 + random.randint(-20, 20))
            self.temperature.transmit(cause=c104.Cot.SPONTANEOUS)
        if n % 10 == 0:
            self.energy.value = self.energy.value + random.randint(5, 20)
        if random.random() < 0.01:          # fire alarm: a rare spontaneous event
            self.alarm.value = not self.alarm.value
            self.alarm.transmit(cause=c104.Cot.SPONTANEOUS)


class BreakerRequest(BaseModel):
    state: str          # "OPEN" or "CLOSE"


class LocalModeRequest(BaseModel):
    enabled: bool


def create_api(sub: Substation) -> FastAPI:
    api = FastAPI(title="Substation simulator")
    api.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

    @api.get("/state")
    def get_state():
        return sub.state()

    @api.post("/breaker")
    def operate(req: BreakerRequest):
        sub.operate_locally(close=req.state.upper() in ("CLOSE", "CLOSED", "ON"))
        return sub.state()

    @api.post("/local-mode")
    def local_mode(req: LocalModeRequest):
        sub.local_mode = req.enabled
        print(f"[sim] local mode {'ON (remote commands refused)' if req.enabled else 'OFF'}")
        return sub.state()

    return api


def main() -> None:
    ap = argparse.ArgumentParser(description="Fake IEC 104 substation")
    ap.add_argument("--port", type=int, default=2404)
    ap.add_argument("--ca", type=int, default=1)
    ap.add_argument("--api-port", type=int, default=8090)
    ap.add_argument("--api-host", default="127.0.0.1", help="0.0.0.0 inside Docker")
    ap.add_argument("--bad-quality", action="store_true")
    ap.add_argument("--refuse-commands", action="store_true")
    args = ap.parse_args()
    sys.stdout.reconfigure(line_buffering=True)

    sub = Substation(args.port, args.ca, args.refuse_commands)
    sub.server.start()
    print(f"[sim] IEC 104 server on 0.0.0.0:{args.port}, CA={args.ca}")

    if args.api_port:
        config = uvicorn.Config(create_api(sub), host=args.api_host, port=args.api_port, log_level="warning")
        threading.Thread(target=uvicorn.Server(config).run, daemon=True).start()
        print(f"[sim] demo API on http://{args.api_host}:{args.api_port}/state")

    n = 0
    try:
        while True:
            time.sleep(1)
            n += 1
            if sub.server.has_active_connections:
                sub.tick(n, args.bad_quality)
    except KeyboardInterrupt:
        pass
    finally:
        sub.server.stop()
        print("[sim] stopped")


if __name__ == "__main__":
    main()
