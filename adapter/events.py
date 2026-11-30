"""
Traffic trace: what happened, in order (IEC 104 frames, JSON values, commands).
Clients read it with GET /events?after=<last id>; each event is also printed to the console (docker logs).
"""
import logging
import struct
import threading
import time
from collections import deque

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
    """
    Last events in memory (GET /events) and, optionally, one console line per event (docker logs).

    c104 may report a JSON value a moment before the raw frame that carried it. A new event
    therefore waits SETTLE_S before anyone can read it; in that time a late frame is put in
    front of its JSON line. Readers only ever see settled events, so ids never change after
    being read: no line is skipped or shown twice.
    """
    SETTLE_S = 0.3

    def __init__(self, size: int = 500, log_to_console: bool = True):
        self._items: deque[dict] = deque(maxlen=size)
        self._next_id = 1
        self._lock = threading.Lock()
        if log_to_console:
            threading.Thread(target=self._print_loop, daemon=True).start()

    def add(self, source: str, target: str, text: str, kind: str = "system", ioa: int | None = None,
            raw: str | None = None) -> None:
        with self._lock:
            now = time.monotonic()
            event = {"id": 0, "time": codec.now(), "from": source, "to": target, "text": text, "kind": kind,
                     "ioa": ioa, "raw": raw, "_t": now}
            items = list(self._items)
            pos = len(items)
            if source == "RTU" and ioa is not None:      # a frame goes before its own, not yet settled, JSON line
                while pos > 0 and len(items) - pos < 3 and items[pos - 1]["ioa"] == ioa                         and items[pos - 1]["text"].startswith("JSON") and now - items[pos - 1]["_t"] < self.SETTLE_S:
                    pos -= 1
            items.insert(pos, event)
            first_id = items[pos + 1]["id"] if pos + 1 < len(items) else self._next_id
            for i, e in enumerate(items[pos:]):           # only unsettled (unread) events get a new id
                e["id"] = first_id + i
            self._next_id = items[-1]["id"] + 1
            self._items = deque(items, maxlen=self._items.maxlen)

    def after(self, event_id: int) -> list[dict]:
        """Settled events with an id above event_id, oldest first."""
        settled_before = time.monotonic() - self.SETTLE_S
        out = []
        with self._lock:
            for e in self._items:
                if e["id"] <= event_id:
                    continue
                if e["_t"] > settled_before:
                    break                                 # the rest is still settling
                out.append({k: v for k, v in e.items() if k != "_t"})
        return out

    def _print_loop(self) -> None:
        """One console line per event, in the same order clients see."""
        printed = 0
        while True:
            time.sleep(0.2)
            for e in self.after(printed):
                log.info("%-8s -> %-8s %s%s", e["from"], e["to"], e["text"], f"  [{e['raw']}]" if e["raw"] else "")
                printed = e["id"]
