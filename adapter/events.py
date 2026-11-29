"""
Traffic trace: what happened, in order (IEC 104 frames, JSON values, commands).
Clients read it with GET /events?after=<last id>; each event is also printed to the console (docker logs).
"""
import logging
import struct
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone

import c104

from . import codec

log = logging.getLogger("traffic")

LABELS = {
    "M_SP": "single point", "M_DP": "switch position", "M_ME": "measurement", "M_IT": "counter",
    "M_EI": "end of initialization", "C_SC": "single command", "C_DC": "switch command",
    "C_SE": "set-point", "C_IC": "general interrogation", "C_CI": "counter interrogation",
    "C_CS": "clock sync",
}
COT_TEXT = {
    c104.Cot.ACTIVATION: "request",
    c104.Cot.ACTIVATION_TERMINATION: "finished",
    c104.Cot.DEACTIVATION: "cancel",
}


def kind_of(type_name: str) -> str:
    """Group used by the screen to color / filter the log."""
    if type_name.startswith(("M_ME", "M_IT")):
        return "measurement"
    if type_name.startswith(("C_SC", "C_DC", "C_SE", "C_RC")):
        return "command"
    if type_name.startswith(("M_SP", "M_DP")):
        return "status"
    return "system"


def describe_frame(frame: dict) -> str:
    """One readable line for an IEC 104 frame, e.g. 'C_DC_NA_1 switch command SELECT OPEN, IOA 5001, request'."""
    t = frame["type"].name
    parts = [t, LABELS.get(t[:4], "")]
    cot = frame["cot"]
    if t.startswith(("C_SC", "C_DC", "C_SE")) and cot in (c104.Cot.ACTIVATION, c104.Cot.ACTIVATION_CON):
        parts.append("SELECT" if frame["select"] else "EXECUTE")
        parts.append(_command_value(t, frame["elements"]))
    if cot == c104.Cot.ACTIVATION_CON:
        reason = "confirmation NEGATIVE (refused)" if frame["negative"] else "confirmation positive"
    else:
        reason = COT_TEXT.get(cot) or codec.reason(cot)
    return f"{' '.join(p for p in parts if p)}, IOA {frame['firstInformationObjectAddress']}, {reason}"


def _command_value(type_name: str, elements: str) -> str:
    data = bytes.fromhex(elements)          # 3 bytes IOA + information element
    if len(data) < 4:
        return ""
    if type_name.startswith("C_DC"):
        return {1: "OPEN", 2: "CLOSE"}.get(data[3] & 0x03, "?")
    if type_name.startswith("C_SC"):
        return "ON" if data[3] & 0x01 else "OFF"
    if type_name.startswith("C_SE_NC") and len(data) >= 7:
        return f"{struct.unpack('<f', data[3:7])[0]:g}"
    return ""


class EventLog:
    """Last events in memory (GET /events) and, optionally, one console line per event (docker logs)."""

    def __init__(self, size: int = 500, log_to_console: bool = True):
        self._items: deque[dict] = deque(maxlen=size)
        self._next_id = 1
        self._lock = threading.Lock()
        if log_to_console:
            threading.Thread(target=self._print_loop, daemon=True).start()

    def add(self, source: str, target: str, text: str, kind: str = "system", ioa: int | None = None,
            raw: str | None = None) -> None:
        with self._lock:
            event = {"id": 0, "time": codec.now(), "from": source, "to": target, "text": text, "kind": kind,
                     "ioa": ioa, "raw": raw}
            items = list(self._items)
            # c104 may report the JSON value before the raw frame that carried it:
            # put an incoming frame before the JSON made from it (same IOA, last few events)
            pos = len(items)
            if source == "RTU" and ioa is not None:
                while pos > 0 and len(items) - pos < 3 and items[pos - 1]["ioa"] == ioa \
                        and items[pos - 1]["text"].startswith("JSON"):
                    pos -= 1
            items.insert(pos, event)
            first_id = items[pos + 1]["id"] if pos + 1 < len(items) else self._next_id
            for i, e in enumerate(items[pos:]):      # keep ids in order of position
                e["id"] = first_id + i
            self._next_id = items[-1]["id"] + 1
            self._items = deque(items, maxlen=self._items.maxlen)

    def after(self, event_id: int) -> list[dict]:
        with self._lock:
            return [e for e in self._items if e["id"] > event_id]

    def _print_loop(self) -> None:
        """Print events to the console a moment late, so they appear in the corrected order."""
        printed = 0
        while True:
            time.sleep(0.2)
            ready_before = datetime.now(timezone.utc) - timedelta(seconds=0.15)   # let late frames be re-ordered first
            for e in self.after(printed):
                if datetime.fromisoformat(e["time"].replace("Z", "+00:00")) > ready_before:
                    break
                log.info("%-8s -> %-8s %s%s", e["from"], e["to"], e["text"], f"  [{e['raw']}]" if e["raw"] else "")
                printed = e["id"]
