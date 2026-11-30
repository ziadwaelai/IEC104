"""
IEC 104 side of the adapter, using the c104 library (it handles the connection,
heartbeats, acknowledgements and reconnects).

  - receive: every value from a device  -> on_value(dict)
  - send:    send_command(...)           -> waits for the device answer -> dict
  - every IEC 104 data frame in/out      -> on_frame(device, "in"/"out", frame) (for the demo log)

Note: no `from __future__ import annotations` in this file: c104 checks the real
type hints of callback functions.
"""
import logging
import socket
import threading
import time
from typing import Callable

import c104

from . import codec
from .config import Settings

log = logging.getLogger("iec104")

COMMAND_ERRORS = {
    "refused": "device refused the command",
    None: "no answer from the device in time",
}


def _resolve(host: str, wait_s: int = 30) -> str:
    """Host name -> IP. Waits a little: in Docker the device container may start after us."""
    for attempt in range(wait_s):
        try:
            return socket.gethostbyname(host)
        except socket.gaierror:
            if attempt == 0:
                log.warning("device host '%s' not found yet, waiting up to %s s...", host, wait_s)
            time.sleep(1)
    raise RuntimeError(f"device host '{host}' not found")


class CommandError(Exception):
    """The command was not sent (unknown point, bad value, device offline...)."""


class Iec104:
    def __init__(self, settings: Settings, on_value: Callable[[dict], None], on_status: Callable[[dict], None],
                 on_frame: Callable[[str, str, dict], None] | None = None):
        self.settings = settings
        self.on_value = on_value
        self.on_status = on_status
        self.on_frame = on_frame
        self.devices = {d.name: d for d in settings.devices}
        self.connections: dict[str, c104.Connection] = {}
        self._names: dict[tuple[str, int], str] = {}         # (ip, port) -> device name
        self._waiting: dict[tuple, dict] = {}                # commands waiting for the device answer
        self._lock = threading.Lock()

        self.client = c104.Client()
        self.client.on_new_station(callable=self._on_new_station)
        self.client.on_new_point(callable=self._on_new_point)

        for dev in settings.devices:
            # Init.ALL = after every (re)connect: General Interrogation + clock sync
            ip = _resolve(dev.host)                  # c104 needs an IP; config may use a host name
            conn = self.client.add_connection(ip=ip, port=dev.port, init=c104.Init.ALL)
            self.connections[dev.name] = conn
            self._names[(conn.ip, conn.port)] = dev.name
            for ca in dev.common_addresses:
                conn.add_station(common_address=ca)
            conn.on_state_change(callable=self._on_state_change)
            conn.on_unexpected_message(callable=self._on_unexpected_message)
            conn.on_receive_raw(callable=self._on_receive_raw)
            conn.on_send_raw(callable=self._on_send_raw)

        # command points must exist before we can send to them
        for p in settings.points.values():
            conn = self.connections.get(p.device)
            if p.is_command and conn:
                station = conn.get_station(p.ca) or conn.add_station(common_address=p.ca)
                mode = c104.CommandMode.SELECT_AND_EXECUTE if p.type.startswith("C_DC") else c104.CommandMode.DIRECT
                station.add_point(io_address=p.ioa, type=getattr(c104.Type, p.type), command_mode=mode)

    def start(self) -> None:
        self.client.start()

    def stop(self) -> None:
        self.client.stop()

    # ============================================================ IEC 104 -> JSON

    def _on_new_station(self, client: c104.Client, connection: c104.Connection, common_address: int) -> None:
        connection.add_station(common_address=common_address)

    def _on_new_point(self, client: c104.Client, station: c104.Station, io_address: int, point_type: c104.Type) -> None:
        # points are discovered automatically, no need to list them all in signals.csv
        point = station.add_point(io_address=io_address, type=point_type)
        if point:
            point.on_receive(callable=self._on_receive)

    def _on_receive(self, point: c104.Point, previous_info: c104.Information, message: c104.IncomingMessage) -> c104.ResponseState:
        self._emit(point.station.connection, point.station.common_address, point.io_address,
                   point.type, point.info, message)
        return c104.ResponseState.SUCCESS

    def _on_unexpected_message(self, connection: c104.Connection, message: c104.IncomingMessage, cause: c104.Umc) -> None:
        # c104 ties a point to ONE type. Devices often send the GI snapshot without time stamp
        # (e.g. M_DP_NA_1) and live changes with time stamp (M_DP_TB_1) for the same point.
        # c104 reports the second type as "mismatched"; we still publish it instead of losing it.
        if cause != c104.Umc.MISMATCHED_TYPE_ID or int(message.type) >= 45:
            return
        message.first()                    # reset; next() then moves to each object in turn (first one included)
        while message.next():
            self._emit(connection, message.common_address, message.io_address, message.type, message.info, message)

    def _emit(self, connection, ca: int, ioa: int, ptype: c104.Type, info: c104.Information, message) -> None:
        try:
            device = self._names.get((connection.ip, connection.port), "?")
            point = self.settings.points.get((device, ca, ioa))
            quality, flags = codec.quality(info.quality)
            self.on_value({
                "device": device,
                "ca": ca,
                "ioa": ioa,
                "name": point.name if point else None,
                "unit": point.unit if point else None,
                "type": ptype.name,
                "value": codec.value(info.value, point.scale if point else 1),
                "quality": quality,
                "qualityFlags": flags,
                "reason": codec.reason(message.cot),
                "test": message.is_test,
                "deviceTime": codec.device_time(info.recorded_at, self.devices[device].timezone),
                "receivedTime": codec.now(),
            })
        except Exception:  # never break the protocol thread
            log.exception("could not convert value of IOA %s", ioa)

    def _on_state_change(self, connection: c104.Connection, state: c104.ConnectionState) -> None:
        device = self._names.get((connection.ip, connection.port), "?")
        connected = state == c104.ConnectionState.OPEN   # fully started (snapshot done), not just TCP open
        self.on_status({"device": device, "state": state.name, "connected": connected, "time": codec.now()})

    # ============================================================ JSON -> IEC 104

    def interrogation(self, device: str) -> bool:
        """Ask the device to send all its values again."""
        conn = self._connected(device)
        return all(conn.interrogation(common_address=ca) for ca in self.devices[device].common_addresses)

    def send_command(self, device: str, ca: int, ioa: int, value) -> dict:
        point = self.settings.points.get((device, ca, ioa))
        if not point or not point.is_command:
            raise CommandError(f"{device}/{ca}/{ioa} is not a command point in signals.csv")
        if not point.writable:
            raise CommandError(f"{device}/{ca}/{ioa} is not writable in signals.csv")
        conn = self._connected(device)
        c104_point = conn.get_station(ca).get_point(ioa)
        try:
            c104_point.value = codec.command_value(point.type, value)
        except (ValueError, TypeError) as e:
            raise CommandError(str(e)) from e

        key = (device, ca, ioa)
        with self._lock:
            if key in self._waiting:
                raise CommandError("another command for this point is still running")
            waiting = self._waiting[key] = {"event": threading.Event(), "answer": None}

        started = time.perf_counter()
        try:
            # For select-before-operate c104 sends select + execute itself. For direct commands
            # it returns right after sending, so we wait for the device answer (_on_receive_raw).
            if c104_point.transmit(cause=c104.Cot.ACTIVATION):
                waiting["event"].wait(self.settings.command_timeout_s)
            else:
                waiting["answer"] = "refused"
        finally:
            with self._lock:
                self._waiting.pop(key, None)

        answer = waiting["answer"]
        return {
            "device": device, "ca": ca, "ioa": ioa, "name": point.name, "value": value,
            "status": "confirmed" if answer == "confirmed" else "failed",
            "error": None if answer == "confirmed" else COMMAND_ERRORS.get(answer, f"device answered: {answer}"),
            "durationMs": int((time.perf_counter() - started) * 1000),
            "time": codec.now(),
        }

    def _on_send_raw(self, connection: c104.Connection, data: bytes) -> None:
        frame = self._decode(data)
        if frame and self.on_frame:
            self.on_frame(self._names.get((connection.ip, connection.port), "?"), "out", frame)

    def _on_receive_raw(self, connection: c104.Connection, data: bytes) -> None:
        frame = self._decode(data)
        if not frame:
            return
        device = self._names.get((connection.ip, connection.port), "?")
        if self.on_frame:
            self.on_frame(device, "in", frame)

        # catch the device answer (activation confirmation) to a command we are waiting for
        key = (device, frame["commonAddress"], frame["firstInformationObjectAddress"])
        waiting = self._waiting.get(key)
        if not waiting or frame["select"]:            # not ours, or only the "select" step
            return
        cot = frame["cot"]
        if cot == c104.Cot.ACTIVATION_CON:
            waiting["answer"] = "refused" if frame["negative"] else "confirmed"
        elif cot in (c104.Cot.UNKNOWN_TYPE_ID, c104.Cot.UNKNOWN_COT, c104.Cot.UNKNOWN_CA, c104.Cot.UNKNOWN_IOA):
            waiting["answer"] = cot.name.lower()
        else:
            return
        waiting["event"].set()

    @staticmethod
    def _decode(data: bytes) -> dict | None:
        """Raw APDU -> dict, only for I-frames (data). S/U frames (acks, heartbeat) -> None."""
        if len(data) < 7 or data[2] & 0x01:
            return None
        try:
            frame = c104.explain_bytes_dict(apdu=data)
        except Exception:
            return None
        frame["raw"] = data.hex(" ").upper()          # the real bytes on the wire, for the trace
        return frame

    def _connected(self, device: str) -> c104.Connection:
        conn = self.connections.get(device)
        if conn is None:
            raise CommandError(f"unknown device '{device}'")
        if not conn.is_connected:
            raise CommandError(f"device '{device}' is not connected")
        return conn
