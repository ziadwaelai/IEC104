"""
Event log for the demo screen: what happened, in order (IEC 104 frames, JSON, commands).
The screen reads it with GET /events?after=<last id>.
"""
import struct
import threading
from collections import deque

import c104

from . import codec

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
    def __init__(self, size: int = 500):
        self._items: deque[dict] = deque(maxlen=size)
        self._next_id = 1
        self._lock = threading.Lock()

    def add(self, source: str, target: str, text: str, kind: str = "system") -> None:
        with self._lock:
            self._items.append({"id": self._next_id, "time": codec.now(), "from": source,
                                "to": target, "text": text, "kind": kind})
            self._next_id += 1

    def after(self, event_id: int) -> list[dict]:
        with self._lock:
            return [e for e in self._items if e["id"] > event_id]
